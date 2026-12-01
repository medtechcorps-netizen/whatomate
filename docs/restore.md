# PostgreSQL restore drills

The staging drill measures recovery of the application against a point-in-time restore. The production fork drill measures how long the managed database takes to become available. Record each completed drill separately in `release/deployment/drills.json`. The release policy requires both observations to be within 90 days for an active forward database change. See the [release runbook](release.md).

## Staging point-in-time restore

1. Before the recovery point, capture the synthetic contact baseline described below on the original staging deployment. Leave that contact unchanged through the recovery point. At drill start, retain the original PostgreSQL UUID, app ID, active deployment ID, private AppSpec and ordinary staging target export in the owner's private drill record. Record the UTC start time, the recovery point one hour before it, and the expected release images.
2. Restore that point to a new PostgreSQL 17 cluster. Record its ID and the UTC time it becomes online. Check the team, region and VPC against the staging target. Keep the original cluster available for the return.
3. Prepare the proposed switch using the read-only plan below. The staging template names its PostgreSQL components `staging-runtime` (user `rereply_app`) and `staging-owner` (user `doadmin`). A reviewed cutover must bind both to the restored cluster and verify the effective URLs in the web service and pre-deploy job. Preserve the staging app, Valkey, product images and synthetic tenant.
4. Run the protected release workflow in `stage` mode with `drill=none`. Record the run and attempt, verified deployment, successful migration and health checks. Compare the app and active deployment specs, both database bindings, release digests and restored synthetic state. Require all 13 CRM checks to pass and record the finish time. If a check fails, preserve the failed result and investigate before recording a successful drill.
5. Return staging to its original PostgreSQL cluster before reopening it. Close the owner journal, restore the ordinary `STAGING_TARGET_JSON`, and submit both the restored-target evidence and original-target closeout with the UTC times and temporary resource disposition in a reviewed PR.

### Prepare the staging switch

Use the original private setup target, images and state from [staging setup](staging.md). Read the expected team fingerprint independently from the staging pin and the restored cluster ID from the provider's PITR operation. Each of the source PostgreSQL, restored PostgreSQL and Valkey clusters must have the staging app as its sole trusted source.

```powershell
py -3 release/staging/setup.py restore-switch --plan `
  --team-sha256 $confirmedStagingTeamSha256 --restored-postgres-id $restoredPostgresId `
  --target $targetFile --images $imagesFile --private-file $privateFile
```

The command verifies the current app and active deployment against each other and the staging template, using the observed product image digests. It resolves both database component names to the exact source and restored IDs. It constructs three proposed `SECRET` values in memory from the restored cluster's private TLS endpoint and role credentials. The web service and pre-deploy job use the runtime role for `WHATOMATE_DATABASE__URL`. Only the pre-deploy job receives the owner role through `WHATOMATE_DATABASE__MIGRATION_URL`. A second read checks the app, deployment and cluster inventory. Save the JSON summary with the drill record. Its two public-spec fingerprints exclude secret values.

### Verify the fork and proposed staging target

DigitalOcean's fork command looks up the source UUID, then sends the source **name** and requested time in `backup_restore` when creating the new cluster. The successful creation response supplies the restored UUID. Subsequent cluster reads display its creation time. The API exposes the requested recovery point only in the original transaction. [DigitalOcean fork command](https://docs.digitalocean.com/reference/doctl/reference/databases/fork/), [doctl fork implementation](https://github.com/digitalocean/doctl/blob/c1b6e216/commands/databases.go#L358-L393), [backup fields](https://github.com/digitalocean/openapi/blob/main/specification/resources/databases/models/database_backup.yml), [cluster fields](https://github.com/digitalocean/openapi/blob/main/specification/resources/databases/models/database_cluster.yml).

When the original authorized fork has an HTTP Archive (HAR 1.2) in the owner's private drill record, supply the SHA-256 recorded independently at the time of the operation and the drill start from that record (UTC, whole seconds, for example `2026-11-27T12:00:00Z`). Use an owner-only file in the private `rereply-staging` directory. The archive must contain the successful source lookup and a single accepted database creation at the DigitalOcean API, including the exact requested point. An archive minimized at capture can retain just the request methods, URLs, timestamps, status codes and necessary JSON fields. The cluster responses supply ID, name, engine, version, region, VPC and creation time. Keep credentials, raw responses and private target files out of logs and source control. If the original audit is unavailable, the basic plan keeps the recovery point unverified.

To verify the proposed protected target as well, use the owner's complete staging setup state and the proposed private `STAGING_TARGET_JSON` in the same owner-only directory. The command verifies the current export against the active app, then compares every proposed field. Only the PostgreSQL ID and name can change.

```powershell
py -3 release/staging/setup.py restore-switch --plan `
  --team-sha256 $confirmedStagingTeamSha256 --restored-postgres-id $restoredPostgresId `
  --target $targetFile --images $imagesFile --private-file $privateFile `
  --fork-har $originalForkHar --fork-har-sha256 $recordedForkHash --drill-started-at $recordedStart `
  --proposed-stage-target $proposedStageTargetFile
```

Save the summary's requested recovery point, the fork fingerprint and both target fingerprints with the drill record. The archive hash ties this comparison to the owner's contemporaneous evidence. Independently check restored synthetic data from step 1 and the provider's first online observation for recovery timing.

### Review and submit the staging switch

Use the repository-owner GitHub login and the owner-authorized ReReply Staging doctl profile. The source staging deployment must already run the three signed product images for the reviewed main commit. Its web image must implement both restore commands. Keep the exclusive maintenance window open through the ordinary staging result and any rollback. The setup command and staging reset share the workstation lock. Coordinate console and automation users so they do not update the staging app during that window.

```powershell
$kit = 'release/staging/setup.py'
$targetArgs = @('--team-sha256', $confirmedStagingTeamSha256, '--restored-postgres-id', $restoredPostgresId,
                '--target', $targetFile, '--images', $imagesFile, '--private-file', $privateFile)
$proofArgs = @('--fork-har', $originalForkHar, '--fork-har-sha256', $recordedForkHash,
               '--drill-started-at', $recordedStart, '--proposed-stage-target', $proposedStageTargetFile)
py -3 -I -S -B $kit restore-switch --plan --owner-components @targetArgs @proofArgs
```

Review `review_sha256`, `component_command_proposal_sha256`, the expected source and restored IDs, the two startup commands and the private target comparison. Record both digests independently. The plan checks both endpoints and both app-scoped roles. It reports the expected commands for the web service and pre-deploy migration on the restored database. Record each command and digest from this specific review.

```powershell
py -3 -I -S -B $kit restore-switch --prepare-reviewed $reviewSha256 @targetArgs @proofArgs
if ($LASTEXITCODE -ne 0) { throw 'Restore review was not reserved' }
py -3 -I -S -B $kit restore-switch --submit-reviewed $reviewSha256 @targetArgs @proofArgs `
  --component-proposal-sha256 $reviewedProposalSha256 --exclusive-maintenance-window
```

Submission verifies the staging team, current main source, repository owner, all three release image signatures, complete proposed AppSpec and release queue. It repeats the provider reads under the maintenance lock, reserves the attempt and marks the journal before the single app update. An interrupted update consumes that attempt. Use reconciliation against the same journal to determine the outcome. Keep authorization values, database URLs and raw provider responses in the private staging environment.

```powershell
py -3 -I -S -B $kit restore-switch --reconcile-reviewed $reviewSha256 @targetArgs `
  --write-stage-target $privateStageEnvelopeFile
```

Choose a new file in the same owner-only `rereply-staging` directory as `$privateFile`. Two stable observations must match the acknowledged deployment and the pre-deploy job must have succeeded. The command atomically writes the ordinary staging target and public restore fingerprints into that file. A provider-encrypted spec can return exit code 2 with `private_stage_target_written` true. This means the acknowledged deployment is ready for the protected component check. A missing acknowledgement, unresolved transition or competing deployment produces no target file. The exporter refuses to overwrite an existing file.

If the submit command times out, run `--reconcile-reviewed` again for the same review. An export request that exits 1 with `restore-target-not-acknowledged` prints the reconciler's status. `source-still-active-outcome-unknown` means the original deployment is still active and the provider response is missing. A matching target without a recorded provider response also leaves attribution unconfirmed. Keep the consumed attempt and maintenance window, inspect the owner journal and provider history, and resolve the incident before proceeding. The app's current topology alone cannot authorize a second submission, a protected staging run or an original-target closeout.

If the provider acknowledged the switch and the private target file already exists, but the caller lost the export result, verify that exact file under the same maintenance window.

```powershell
py -3 -I -S -B $kit restore-switch --reconcile-reviewed $reviewSha256 @targetArgs `
  --observed-stage-target $privateStageEnvelopeFile
```

Require `private_stage_target_verified` to be true. This read-only replay repeats the live observations and checks the complete original file against the acknowledged result and canonical owner state. A provider-encrypted spec can again return exit code 2. A mismatch leaves the file untouched and requires investigation. Retain the verified file for the protected staging run and original-target closeout.

### Verify the restored database through ordinary staging

Use one of the two existing contacts in the private fixture at `canary.fixture.descriptor.klinik.conversations`. Select its `contact_id` and use the synthetic Klinik login in the fixture's workspace. On the original staging deployment, open `/settings/contacts/{contact_id}` with the browser's Network cache disabled. Record the successful `GET /api/contacts/{contact_id}`. Check the request URL, the selected workspace's `X-Organization-ID` header and the fields in the response's `data` object. Record the UTC observation time and the active deployment ID from that maintenance record. Capture this baseline **before the chosen recovery point**, save it privately, and record the SHA-256 of its exact file bytes at capture. A new baseline taken at drill start is too late for a T−1h comparison.

Keep only the following JSON fields in each private sample. Copy the original values, preserving all fractional digits in the API timestamps. The ID and deployment fields contain UUIDs. Keep credentials, other headers and message contents out of the files.

```json
{
  "method": "GET", "status": 200, "url": "<complete request URL>",
  "organization_id": "<selected workspace>", "deployment_id": "<active deployment>",
  "observed_at": "<UTC observation time in RFC 3339>",
  "data": {
    "id": "<response id>", "profile_name": "<response profile_name>",
    "whatsapp_account": "<response whatsapp_account>",
    "created_at": "<response created_at>", "updated_at": "<response updated_at>"
  }
}
```

After reconciliation verifies the restored deployment and exports its target, open the same contact again with the cache disabled. Save the fresh GET in a second owner-only file with that deployment's ID. Before ordinary staging or any canary writes, run the existing target verification with the two samples.

```powershell
py -3 -I -S -B $kit restore-switch --reconcile-reviewed $reviewSha256 @targetArgs `
  --observed-stage-target $privateStageEnvelopeFile `
  --compare-synthetic-contact $baselineFile $baselineSha256 $restoredContactFile
```

The command saves each matching comparison alongside the private owner journal as `restore-switch-<review>-contact-<receipt_file_sha256>.json`. Check its recovery point, original and restored deployments, and both sample digests. Keep both captures with the receipt. An encrypted role URL can still give exit 2 with this comparison present. The protected stage below supplies the role-session proof. If the contact is absent, the response changed or the baseline was late, record the failed comparison and follow the return procedure to restore staging service.

Under the approved maintenance window, keep the original private staging target available and install the newly exported file as the existing `STAGING_TARGET_JSON` secret in the repository's `staging` environment. Use the owner's existing secret-management procedure. The file contains private staging configuration. Keep it off the terminal display, Git and the drill report. Leave the same target installed through the completion of the Release run and any staging rollback.

```powershell
gh workflow run ship.yml --ref main --repo medtechcorps-netizen/whatomate -f mode=stage -f drill=none
```

The protected job checks the original dispatch, owner, main SHA and the source, restored PostgreSQL and Valkey identities. It reads all three app-only firewalls. The web and pre-deploy commands on the accepted deployment must match the reviewed fingerprints. The staging credential fetches the deployment-specific component archives. The web frame must report the runtime user. The migration frame must report the runtime and owner users. Both must identify PostgreSQL 17, the expected database and the restored private endpoint. The job verifies image signatures and repeats the inventory and deployment read before the candidate can replace the temporary probes with the ordinary startup commands.

Retain the deployment and migration receipts, archived component fingerprints, six health checks and 13 CRM results. Compare the restored synthetic state against the independently recorded recovery-point data. A failed CRM check uses the ordinary staging rollback. The rollback job checks the authenticated deploy job's same-run receipt, previous image set, exact before-deployment and spec before restoring the prior probe commands. Record elapsed time on the restored cluster before starting the return. The restored target and the rollback receipt remain part of the drill record.

### Return staging to its original database

The owner selected the pre-drill PostgreSQL cluster as staging’s permanent target. Under the same exclusive maintenance window, compare the SHA-256 of the independently recorded original cluster UUID text with `source_postgres_id_sha256` in the retained owner plan. Match the plan’s `review_sha256` and `component_command_proposal_sha256` to the two digests recorded before submission. Compare its original and restored cluster fingerprints with the same fields under `plan` in the private journal for that review. Reconciliation authenticates that journal against the supplied review digest before reporting its observations. When it returns `required_final_postgres_id_sha256`, require that digest to match the verified original. Keep staging closed if any value differs.

If reconciliation reports `component-response-recorded-source-still-active`, the provider acknowledged the switch and the pre-drill deployment is still active. Check the acknowledged deployment’s provider history for a pending or terminal result. If it failed before activation, use the verified plan above to check the actual database, live AppSpec and active deployment before deciding whether a return update is needed. A failed deployment can leave the live AppSpec different from the active deployment.

If the provider re-encrypted the restored role URLs and an interruption prevented the earlier two-read target export, an original configuration check alone leaves closeout at `restore-close-stage-observation`. Keep the maintenance window, consumed attempt and journal open for owner incident review. Preserve the provider record and temporary resources pending their authorized disposition. Leave the protected staging run, secret update and reopening pending. Record the failure and any verified return to service separately from a successful restore drill.

Use the retained original deployment and private AppSpec to return both `staging-runtime` and `staging-owner` and their three role-specific database URL slots to that cluster through the owner-supervised staging provider procedure. Restore the ordinary web and pre-deploy commands. Wait for the return deployment to become active and the migration to succeed. If the update has an uncertain outcome, keep the window and journal open and inspect the actual app and deployment before another provider write.

Record the temporary restore cluster’s disposition separately. The ordinary staging inventory requires the original PostgreSQL and Valkey clusters. If the temporary cluster is still present, keep the window open until its authorized disposition is complete. Once the original configuration is active, run the following command to close the local journal. It checks the original PostgreSQL and Valkey UUIDs, the ordinary staging names, both app-only firewalls, the original private endpoint and the current app and deployment specifications. It verifies the signed images, original private configuration, migration and six health probes. Two stable reads must agree. The command preserves the consumed attempt and provider acknowledgement under the review, updates the local deployment ID and releases the single-use attempt slot. It performs read-only provider checks.

```powershell
py -3 -I -S -B $kit restore-switch --close-original-reviewed $reviewSha256 @targetArgs --exclusive-maintenance-window `
  --observed-stage-target $privateStageEnvelopeFile
```

Supply the private target file written by the earlier reconciliation. Its two live readings bind the provider-accepted specification and deployment when the provider re-encrypts restored database URLs. Use the same command after an interruption in the maintenance window. Once the attempt slot has closed, a repeat returns the sealed observation. If the window has ended, check the live app, deployment and database identities again before updating the staging secret or reopening staging. The canonical preflight and ordinary target exporter can be used again after a successful close. Require `closed-on-original-target` and compare `verified_final_postgres_id_sha256` with the original cluster fingerprint. Create a fresh ordinary target with `release/deployment/stage_fixture.py export-target` using the closed owner state, following [staging setup](staging.md). Compare the canonical JSON payload digest (excluding the export’s trailing newline) with `ordinary_target_sha256`. Restore that exact file to the existing `STAGING_TARGET_JSON` in the `staging` environment using the owner’s secret-management procedure. Record the update and reopen staging only after it succeeds.

### Record a successful staging drill

Before updating `staging_restore` in `release/deployment/drills.json`, the reviewer must verify the recovery-point data comparison. Match `receipt_file_sha256` to the retained private comparison file, both sample digests to the original captures, and the review and deployment fingerprints to this drill. Retain the restored web and migration role proofs, six health results, all 13 CRM checks, UTC timings and the `closed-on-original-target` receipt with its original-target fingerprint and resource disposition. Include the time and the comparison receipt's digest in the review record. Keep the private files with the owner.

If the comparison or another required observation is missing or failed, record the failed drill privately and leave the existing registry timestamp in place. Return staging to its original database and complete its ordinary service checks. A successful return can close the maintenance window after a failed drill.

## Production fork timing

The repository owner performs this drill against the named production cluster. Record the source ID, fork ID and UTC times privately. As the first access-control step for the fork, restrict trusted sources to the production app only and verify the exact rule before any optional read. Keep the production app bound to its existing cluster.

Record the elapsed minutes from the fork request until the new cluster reports online. An optional `catalog-snapshot -mode sha256` observation may be taken through the authorized scope. The owner destroys the fork the same day, confirms its removal by ID and records the disposal time. Submit the completed drill timestamp in a reviewed PR.

For the private drill record, retain the source database lookup, the fork request and response, all trusted-source reads and updates on that fork, its status polls, its deletion and the subsequent `not_found` readback in request order. Use the minimized HAR format described in `release/staging/verify_fork.py`. Keep credentials, headers and connection data out of this file. For firewall reads retain only each rule's `type` and `value`. [DigitalOcean trusted-source readback](https://docs.digitalocean.com/reference/pydo/reference/databases/list_firewall_rules/)

Use the owner's recorded archive digest, reviewed ship-target digest and independently recorded production source UUID digest. From the reviewed checkout, run the offline reader before submitting the drill record.

```powershell
py -3 -I -S -B release/staging/verify_fork.py --archive $privateForkArchive --archive-sha256 $ownerArchiveSha256 `
  --ship-target release/deployment/ship-target.json --ship-target-sha256 $reviewedShipTargetSha256 `
  --source-id-sha256 $productionSourceUuidSha256 --require-app-firewall
```

The result identifies the first accepted update and the subsequent matching readback for the fork. It reports deletion acceptance and observed absence separately. Keep the production app binding observation and any optional catalog read in the owner's record. The archive covers only recorded control-plane requests.

## Re-pin after a real production restore

1. Identify the actual restored cluster, its exact provider name, both app database bindings and the production app ID. Keep raw IDs and connection details in the private operator record.
2. The owner updates the production environment secret `PRODUCTION_TARGET_JSON` with the restored `postgres_cluster_id`, preserving the production app ID and the existing schema version.
3. A reviewed PR updates `postgres.cluster_name_sha256` in `release/deployment/ship-target.json` to the SHA-256 of the exact UTF-8 restored cluster name. The backup check verifies the cluster ID, name hash, region and version. The app specification check verifies the database bindings against the name hash.
4. Run the ordinary protected `dry-run` against the resulting main commit. Record the owner's approval and the successful terminal summary including the backup and production health checks before resuming promotion.
