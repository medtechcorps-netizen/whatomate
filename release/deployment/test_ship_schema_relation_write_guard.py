"""PR26 source classification against independently reconstructed PG17 catalogs."""

import copy
import hashlib
import json
import unittest

import schema_change
import schema_relation as relation
import schema_tenant_profile as profile
import test_ship_schema_tenant_profile as fixture


GUARD = "rereply_platform_compliance_write_guard"
TEMPLATE = "platform-compliance-write-guard-v7-pg17"
TABLE = "source_profile_v2_items"


def digest(text):
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def trigger_definition(table):
    return (
        f"CREATE TRIGGER {GUARD} BEFORE INSERT OR UPDATE OF organization_id ON public.{table} "
        f"FOR EACH ROW EXECUTE FUNCTION public.{GUARD}()"
    )


def trigger_row(table):
    return {
        "kind": "triggers",
        "identity": f"{table}.{GUARD}",
        "parent": table,
        "attributes": {
            "enabled": "O",
            "internal": "false",
            "function_sha256": digest(f"public.{GUARD}()"),
            "definition_sha256": digest(trigger_definition(table)),
        },
    }


def add_row(document, row):
    document["objects"].append(row)
    document["objects"].sort(key=lambda item: (item["kind"], item["identity"]))


def find_row(document, kind, identity):
    return next(row for row in document["objects"] if (row["kind"], row["identity"]) == (kind, identity))


def guard_fixture(value):
    declaration = json.loads(value[1])
    declaration["operation"].update(format_version=2, write_guard_template=TEMPLATE)
    after = json.loads(value[3])
    add_row(after, trigger_row(TABLE))
    return fixture.bind((value[2], fixture.encoded(after), *value[4:]), declaration)


def classify(value):
    return profile.classify_source(*value, base_sha=fixture.BASE, head_sha=fixture.HEAD)


def catalog_class(value):
    before, after, old_globals, new_globals = map(json.loads, value[2:6])
    suffix = (*value[2:], fixture.BASE, fixture.HEAD)
    return schema_change._v2_catalog_delta(
        before, after, old_globals, new_globals, set(), [], set(),
        relation_source=(value[1], *suffix), profile_source=(value[0], *suffix),
    )


class GuardedRelationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original = fixture.scenario()
        cls.value = guard_fixture(cls.original)

    def test_new_profile_accepts_only_existing_guard_and_preserves_old_descriptor(self):
        for value in (self.value, guard_fixture(fixture.scenario(production=True))):
            self.assertEqual(classify(value).introduced_version, 2)
            self.assertEqual(catalog_class(value), "expand")
            delta = relation.classify_source(value[1], *value[2:], base_sha=fixture.BASE, head_sha=fixture.HEAD)
            self.assertEqual([ref.identity for ref in delta.explained if ref.kind == "triggers"], [f"{TABLE}.{GUARD}"])
            self.assertEqual(delta.statement_sha256, hashlib.sha256(relation.render_statement(delta.operation)).hexdigest())
            self.assertEqual(
                find_row(json.loads(value[2]), "triggers", f"agent_transfers.{GUARD}"),
                trigger_row("agent_transfers"),
            )

        self.assertEqual(classify(self.original).introduced_version, 2)
        with self.assertRaises(profile.TenantProfileSourceRefusal):
            classify(fixture.bind(self.value[2:], json.loads(self.original[1])))
        with self.assertRaises(profile.TenantProfileSourceRefusal):
            classify(fixture.bind(self.original[2:], json.loads(self.value[1])))

    def test_refuses_changed_trigger_child_and_relaxed_tenant_predicate(self):
        definition = trigger_definition(TABLE)
        changes = (
            ("definition_sha256", digest(definition.replace("UPDATE OF organization_id", "UPDATE"))),
            ("definition_sha256", digest(definition.replace("UPDATE OF organization_id", "UPDATE OF id"))),
            ("definition_sha256", digest(definition.replace("BEFORE", "AFTER"))),
            ("enabled", "A"),
            ("internal", "true"),
            ("function_sha256", digest("public.another_function()")),
        )
        for field, value in changes:
            def mutate_trigger(document):
                find_row(document, "triggers", f"{TABLE}.{GUARD}")["attributes"][field] = value

            with self.subTest(field=field, value=value), self.assertRaises(profile.TenantProfileSourceRefusal):
                classify(fixture.mutate_catalog(self.value, mutate_trigger))

        def extra_guard(document):
            row = trigger_row(TABLE)
            row["identity"] = f"{TABLE}.extra_guard"
            add_row(document, row)

        def relaxed_policy(document):
            policy = find_row(document, "policies", f"{TABLE}.rereply_tenant_isolation")
            policy["attributes"]["using_sha256"] = digest("true")

        for change in (extra_guard, relaxed_policy):
            with self.subTest(change=change.__name__), self.assertRaises(profile.TenantProfileSourceRefusal):
                classify(fixture.mutate_catalog(self.value, change))

    def test_refuses_rewritten_baseline_and_overloaded_dependency(self):
        changes = (
            (GUARD, "acl", "MIGRATION_OWNER>PUBLIC:EXECUTE:false"),
            (GUARD, "owner", "RUNTIME"),
            (GUARD, "source_sha256", digest("changed source")),
            ("rereply_platform_compliance_guard_contract", "definition_sha256", digest("different contract")),
        )
        for function, field, value in changes:
            def change(document):
                find_row(document, "functions", f"{function}({digest('')})")["attributes"][field] = value

            # Rebinding both catalogs must not legitimize a changed preexisting callee.
            with self.subTest(function=function, field=field), self.assertRaises(profile.TenantProfileSourceRefusal):
                classify(fixture.mutate_catalog(fixture.mutate_catalog(self.value, change, before=True), change))

        def add_overload(document):
            new = copy.deepcopy(find_row(document, "functions", f"{GUARD}({digest('')})"))
            new["identity"] = f"{GUARD}({digest('integer')})"
            add_row(document, new)

        with self.assertRaises(profile.TenantProfileSourceRefusal):
            classify(fixture.mutate_catalog(self.value, add_overload))

    def test_frozen_core_policy_and_preexisting_trigger_cannot_be_rebound(self):
        changes = (
            ("policies", "agent_transfers.rereply_tenant_isolation", "using_sha256", digest("true")),
            ("triggers", f"messages.{GUARD}", "enabled", "A"),
        )
        for kind, identity, field, value in changes:
            def change(document):
                find_row(document, kind, identity)["attributes"][field] = value

            with self.subTest(identity=identity), self.assertRaises(profile.TenantProfileSourceRefusal):
                classify(fixture.mutate_catalog(fixture.mutate_catalog(self.value, change, before=True), change))

    def test_guard_is_not_a_global_or_existing_table_operation(self):
        value = fixture.relation_fixture.declared_catalogs(mode="global")
        value[6]["operation"].update(format_version=2, write_guard_template=TEMPLATE)
        with self.assertRaises(relation.RelationSourceRefusal):
            relation.classify_source(fixture.encoded(value[6]), *value[:6], base_sha=fixture.BASE, head_sha=fixture.HEAD)

        def remove_guard(document):
            document["objects"].remove(find_row(document, "triggers", f"{TABLE}.{GUARD}"))

        previous = fixture.retained(self.original)
        added = fixture.mutate_catalog(previous, lambda document: add_row(document, trigger_row(TABLE)))
        with self.assertRaises(profile.TenantProfileSourceRefusal):
            profile.validate_retained_pair(*added[2:])

        retained = fixture.retained(self.value)
        profile.validate_retained_pair(*retained[2:])
        removed = fixture.mutate_catalog(retained, remove_guard)
        with self.assertRaises(profile.TenantProfileSourceRefusal):
            profile.validate_retained_pair(*removed[2:])

    def test_unrelated_definer_remains_contract(self):
        def add_definer(document):
            new = copy.deepcopy(find_row(document, "functions", f"{GUARD}({digest('')})"))
            new["identity"] = f"other_new_definer({digest('')})"
            add_row(document, new)

        self.assertEqual(catalog_class(fixture.mutate_catalog(self.value, add_definer)), "contract")
