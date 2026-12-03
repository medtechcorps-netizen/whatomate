"""Use a completed restore observation to run the normal staging candidate and its rollback."""
import copy
from pathlib import Path
import record_transport
import ship_common as common
import spec_images
import stage
import stage_restore as preflight
import stage_restore_overlay as overlay
import stage_restore_session_logs as archives

require = preflight.require
CODE = "target-invalid:restore-stage-transition"


class RestoredStage(stage.StageLane):
    def __init__(self, binding, images, **kwargs):
        # The protected secret stays pinned to the source. The original local target checks
        # run before resolving a restored ID or constructing any provider client.
        super().__init__(**kwargs)
        self.source_target = self.target
        self.binding, self.archived_images = binding, images
        self.session = binding["preflight"]["component_session_target"]
        self.probed_template = overlay.apply_commands(self.template, self.session)
        self.verify_owner_archives = None

    def inventory(self, client):
        # Every reader and pre-PUT writer must prove the complete three-cluster set and firewalls.
        self.target, _ = preflight.check_inventory(client, self.source_target, self.pins, self.production,
                                                   self.binding["fingerprints"])

    def verify_product_images(self, images, expected_source=None):
        return super().verify_product_images(images, expected_source or self.binding["fingerprints"]["source_sha"])

    def validate_observed_spec(self, spec, images):
        web = spec_images.component_map(spec, "services")[overlay.WEB]
        template = self.probed_template if web.get("run_command") else self.template
        stage.contract.validate_spec(spec, self.target, template, images)

    @staticmethod
    def with_images(spec, images):
        if stage.contract.image_set(spec) == images:
            return copy.deepcopy(spec)
        return stage.contract.set_images(spec, images)

    def candidate_spec(self, before, images):
        # End the two instrumented startup commands after their actual archived observations.
        # This is a real app update even when the candidate reproduced identical product digests.
        desired = self.with_images(before, images)
        commands = overlay.component_commands(self.session)
        for group, name in (("services", overlay.WEB), ("jobs", overlay.JOB)):
            component = spec_images.component_map(desired, group)[name]
            require(component["run_command"] == commands[name], CODE)
            normal = spec_images.component_map(self.template, group)[name]
            if "run_command" in normal:
                component["run_command"] = normal["run_command"]
            else:
                del component["run_command"]
        stage.contract.validate_spec(desired, self.target, self.template, images)
        return desired

    def previous_spec(self, current, images):
        return overlay.apply_commands(self.with_images(current, images), self.session)

    def stable(self, client):
        observed = super().stable(client)
        if self.checkpoint == "deploy-preflight":
            require(common.sha256_text(observed.deployment_id) == self.binding["restored_deployment_sha256"]
                    and observed.spec_sha256 == self.binding["restored_spec_sha256"]
                    and observed.images == self.archived_images, CODE)
            if self.verify_owner_archives is not None:
                self.verify_owner_archives()
                self.verify_owner_archives = None
        return observed


def require_ordinary_owner(ctx, control, command):
    env = ctx.env
    preflight.require_owner(env)
    require(env.get("SHIP_MODE") == "stage" and env.get("SHIP_DRILL") == "none"
            and not env.get("SHIP_TARGET_RELEASE")
            and env.get("GITHUB_JOB") == {"deploy": "deploy-staging", "rollback": "staging-rollback"}[command], CODE)
    # ship.yml stages both promotions and standalone stages with SHIP_MODE=stage.
    # The runner supplies the original workflow_dispatch payload independently of that step variable.
    with Path(common.exact_string(env.get("GITHUB_EVENT_PATH"), CODE)).open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    require(0 < len(raw) <= 1024 * 1024, CODE)
    event = common.loads_strict(raw, code=CODE)
    inputs = event["inputs"]
    require(type(inputs) is dict and set(inputs) <= {"mode", "drill", "target_release"}
            and inputs.get("mode") == "stage" and inputs.get("drill") == "none"
            and inputs.get("target_release", "") == "" and event["ref"] in ("main", "refs/heads/main")
            and event["repository"]["id"] == record_transport.REPOSITORY_ID
            and event["repository"]["full_name"] == common.REPOSITORY
            and event["sender"]["type"] == "User" and event["sender"]["login"] == common.APPROVER_LOGIN
            and type(event["sender"]["id"]) is int and event["sender"]["id"] == int(env["GITHUB_REPOSITORY_OWNER_ID"])
            and control["run_attempt"] == 1, CODE)


def make_owner_lane(ctx, control, token, command, rollback_receipt, handoff, **kwargs):
    require_ordinary_owner(ctx, control, command)
    common.exact_keys(handoff, {"schema_version", "fingerprints", "restored_deployment_sha256",
                                "restored_spec_sha256", "source_images"}, CODE)
    common.exact_int(handoff["schema_version"], CODE, 1, 1)
    proof = handoff["fingerprints"]
    owner = overlay.owner_preflight(proof)
    require(proof["source_sha"] == control["sha"], CODE)
    source, pins = kwargs["target"], kwargs["pins"]
    preflight.check_original_target(source, proof, pins)
    restored = common.require_sha256(handoff["restored_deployment_sha256"], CODE)
    spec = common.require_sha256(handoff["restored_spec_sha256"], CODE)
    require(restored != proof["deployment_id_sha256"] and spec != proof["source_spec_sha256"], CODE)
    images = spec_images.require_image_set(handoff["source_images"], CODE)
    binding = {"fingerprints": proof, "preflight": owner, "restored_deployment_sha256": restored,
               "restored_spec_sha256": spec}
    if command == "rollback":
        # Previous images, deployment and full spec came from this run's successful stage job.
        require(rollback_receipt is not None and rollback_receipt["before_deployment_sha256"] == restored
                and rollback_receipt["before_spec_sha256"] == spec and rollback_receipt["previous_images"] == images
                and rollback_receipt["previous_source_sha"] == control["sha"] and rollback_receipt["drill"] == "none", CODE)
    def client(*, allow_put):
        return preflight.InventoryClient(source, token, pins, proof["restored_postgres_id_sha256"],
                                         ctx.deps.opener, allow_put=allow_put)
    lane = RestoredStage(binding, images, **dict(kwargs, client_factory=client))
    if command == "deploy":
        def observe():
            observed_images, reports = archives.observed_archives(source, token, pins, kwargs["production"],
                lane.probed_template, binding, lane.session, control["sha"], kwargs["verify_products"],
                ctx.deps.opener, archives.download, ctx.now, framed=True)
            require(observed_images == images, CODE)
            ctx.out.summary(["Verified the restored deployment's web and pre-deploy database sessions.",
                *[f"- {row['component']} {row['log_type']} {row['framed_record_sha256']}" for row in reports]])
        lane.verify_owner_archives = observe
    return lane
