package database

import (
	"context"

	"github.com/jackc/pgx/v5"
)

// The seed observer has a closed table set, separate from catalog capture's
// metadata-only global allowlist. Owning a relation alone does not establish
// all-row visibility when FORCE RLS is enabled.
func planSeedTables(ctx context.Context, tx pgx.Tx, tables ...string) error {
	for _, table := range tables {
		if ctx.Err() != nil {
			return errPlanSeedUnavailable
		}
		switch table {
		case "permissions", "custom_roles", "role_permissions", "organizations", "users",
			"resellers", "reseller_members", "plans", "plan_prices", "plan_entitlements":
			var allowed bool
			err := tx.QueryRow(ctx, `SELECT c.relkind='r' AND c.relpersistence='p'
 AND c.relowner=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=current_user)
 AND pg_catalog.has_table_privilege(current_user,c.oid,'SELECT')
 AND NOT c.relrowsecurity AND NOT c.relforcerowsecurity
 AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_policy p WHERE p.polrelid=c.oid)
 AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_inherits i WHERE i.inhparent=c.oid OR i.inhrelid=c.oid)
 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='public' AND c.relname=$1`, table).Scan(&allowed)
			if err != nil || !allowed {
				return errPlanSeedUnavailable
			}
		case "widgets":
			if err := planSeedTenantTable(ctx, tx, table); err != nil {
				return err
			}
		default:
			return errPlanSeedUnavailable
		}
	}
	return nil
}

func planSeedTenantTable(ctx context.Context, tx pgx.Tx, table string) error {
	var allowed bool
	var using, check string
	err := tx.QueryRow(ctx, `SELECT c.relkind='r' AND c.relpersistence='p'
 AND c.relowner=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=current_user)
 AND pg_catalog.has_table_privilege(current_user,c.oid,'SELECT')
 AND c.relrowsecurity AND c.relforcerowsecurity
 AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_inherits i WHERE i.inhparent=c.oid OR i.inhrelid=c.oid)
 AND (SELECT pg_catalog.count(*) FROM pg_catalog.pg_policy p WHERE p.polrelid=c.oid)=2
 AND EXISTS(SELECT 1 FROM pg_catalog.pg_policy m WHERE m.polrelid=c.oid AND m.polname='rereply_migration_access'
  AND m.polpermissive AND m.polcmd='*' AND m.polroles=ARRAY[c.relowner]::oid[]
  AND pg_catalog.pg_get_expr(m.polqual,m.polrelid,false)='true'
  AND pg_catalog.pg_get_expr(m.polwithcheck,m.polrelid,false)='true')
 AND tenant.polpermissive AND tenant.polcmd='*' AND pg_catalog.array_length(tenant.polroles,1)=1
 AND role.oid<>c.relowner AND NOT role.rolsuper AND NOT role.rolbypassrls AND NOT role.rolcreaterole AND NOT role.rolreplication
 AND NOT pg_catalog.pg_has_role(role.oid,c.relowner,'MEMBER'),
 COALESCE(pg_catalog.pg_get_expr(tenant.polqual,tenant.polrelid,false),''),
 COALESCE(pg_catalog.pg_get_expr(tenant.polwithcheck,tenant.polrelid,false),'')
 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
 JOIN pg_catalog.pg_policy tenant ON tenant.polrelid=c.oid AND tenant.polname='rereply_tenant_isolation'
 JOIN pg_catalog.pg_roles role ON role.oid=tenant.polroles[1]
 WHERE n.nspname='public' AND c.relname=$1`, table).Scan(&allowed, &using, &check)
	if err != nil || !allowed {
		return errPlanSeedUnavailable
	}
	expected, err := canonicalTenantPolicyExpression(table)
	if err != nil {
		return errPlanSeedUnavailable
	}
	u, err := canonicalizeTenantPolicyExpression(using)
	if err != nil {
		return errPlanSeedUnavailable
	}
	c, err := canonicalizeTenantPolicyExpression(check)
	if err != nil || u != expected || c != expected {
		return errPlanSeedUnavailable
	}
	return planSeedPolicyDependencies(ctx, tx, table)
}

// Match the existing complete read-only tenant-policy dependency validator.
// The pgx route cannot borrow a GORM pool while its caller owns the snapshot.
func planSeedPolicyDependencies(ctx context.Context, tx pgx.Tx, table string) error {
	relations, err := canonicalTenantPolicyRelationNames(table)
	if err != nil {
		return errPlanSeedUnavailable
	}
	var policy, procedures, currentSetting, unexpectedProcedures, relationCount, expectedRelations, unexpectedRelations, operators, unexpectedOperators, unexpectedTypes int64
	err = tx.QueryRow(ctx, planSeedPolicyDependencySQL, table, relations).Scan(&policy, &procedures, &currentSetting, &unexpectedProcedures,
		&relationCount, &expectedRelations, &unexpectedRelations, &operators, &unexpectedOperators, &unexpectedTypes)
	if err != nil || policy != 1 || procedures != currentSetting || unexpectedProcedures != 0 || relationCount != int64(len(relations)) ||
		expectedRelations != int64(len(relations)) || unexpectedRelations != 0 || unexpectedOperators != 0 || unexpectedTypes != 0 {
		return errPlanSeedUnavailable
	}
	return nil
}

const planSeedPolicyDependencySQL = `WITH target_policy AS (
 SELECT policy.oid FROM pg_catalog.pg_policy policy
 JOIN pg_catalog.pg_class relation ON relation.oid=policy.polrelid
 JOIN pg_catalog.pg_namespace namespace ON namespace.oid=relation.relnamespace
 WHERE namespace.nspname='public' AND relation.relname=$1 AND policy.polname='rereply_tenant_isolation'
), dependency AS (
 SELECT dependency.* FROM pg_catalog.pg_depend dependency JOIN target_policy ON target_policy.oid=dependency.objid
 WHERE dependency.classid='pg_catalog.pg_policy'::pg_catalog.regclass
)
SELECT (SELECT pg_catalog.count(*) FROM target_policy),
 pg_catalog.count(DISTINCT procedure.oid) FILTER(WHERE dependency.refclassid='pg_catalog.pg_proc'::pg_catalog.regclass),
 pg_catalog.count(DISTINCT procedure.oid) FILTER(WHERE procedure.oid=pg_catalog.to_regprocedure('pg_catalog.current_setting(text,boolean)')),
 pg_catalog.count(DISTINCT procedure.oid) FILTER(WHERE dependency.refclassid='pg_catalog.pg_proc'::pg_catalog.regclass AND procedure.oid<>pg_catalog.to_regprocedure('pg_catalog.current_setting(text,boolean)')),
 pg_catalog.count(DISTINCT relation.oid) FILTER(WHERE dependency.refclassid='pg_catalog.pg_class'::pg_catalog.regclass),
 pg_catalog.count(DISTINCT relation.oid) FILTER(WHERE dependency.refclassid='pg_catalog.pg_class'::pg_catalog.regclass AND relation_namespace.nspname='public' AND relation.relname=ANY($2::text[])),
 pg_catalog.count(DISTINCT relation.oid) FILTER(WHERE dependency.refclassid='pg_catalog.pg_class'::pg_catalog.regclass AND NOT(relation_namespace.nspname='public' AND relation.relname=ANY($2::text[]))),
 pg_catalog.count(DISTINCT operator.oid) FILTER(WHERE dependency.refclassid='pg_catalog.pg_operator'::pg_catalog.regclass),
 pg_catalog.count(DISTINCT operator.oid) FILTER(WHERE dependency.refclassid='pg_catalog.pg_operator'::pg_catalog.regclass AND (operator_namespace.nspname<>'pg_catalog' OR operator.oprname<>'=')),
 pg_catalog.count(DISTINCT referenced_type.oid) FILTER(WHERE dependency.refclassid='pg_catalog.pg_type'::pg_catalog.regclass AND NOT(type_namespace.nspname='pg_catalog' AND referenced_type.typname IN('bool','text','uuid')))
FROM dependency
LEFT JOIN pg_catalog.pg_proc procedure ON dependency.refclassid='pg_catalog.pg_proc'::pg_catalog.regclass AND procedure.oid=dependency.refobjid
LEFT JOIN pg_catalog.pg_class relation ON dependency.refclassid='pg_catalog.pg_class'::pg_catalog.regclass AND relation.oid=dependency.refobjid
LEFT JOIN pg_catalog.pg_namespace relation_namespace ON relation_namespace.oid=relation.relnamespace
LEFT JOIN pg_catalog.pg_operator operator ON dependency.refclassid='pg_catalog.pg_operator'::pg_catalog.regclass AND operator.oid=dependency.refobjid
LEFT JOIN pg_catalog.pg_namespace operator_namespace ON operator_namespace.oid=operator.oprnamespace
LEFT JOIN pg_catalog.pg_type referenced_type ON dependency.refclassid='pg_catalog.pg_type'::pg_catalog.regclass AND referenced_type.oid=dependency.refobjid
LEFT JOIN pg_catalog.pg_namespace type_namespace ON type_namespace.oid=referenced_type.typnamespace`

// IdentityPrerequisiteVisibility contains only the fixed inventory relation
// labels. A false guard means unverified visibility, never zero customer rows.
type IdentityPrerequisiteVisibility struct {
	Table       string `json:"table"`
	GuardPassed bool   `json:"guard_passed"`
}

// ObserveIdentityPrerequisiteVisibility uses the same catalog-only relation,
// policy-expression and dependency validators as the inventory. It never reads
// relation rows, establishes an organization scope or grants inventory access.
func ObserveIdentityPrerequisiteVisibility(ctx context.Context, tx pgx.Tx) ([]IdentityPrerequisiteVisibility, error) {
	unavailable := errPlanSeedUnavailable
	if ctx == nil || ctx.Err() != nil || tx == nil || tx.Conn() == nil {
		return nil, unavailable
	}
	if _, ok := ctx.Deadline(); !ok {
		return nil, unavailable
	}
	var bounded bool
	if err := tx.QueryRow(ctx, `SELECT pg_catalog.current_setting('transaction_read_only')='on'
 AND pg_catalog.current_setting('transaction_isolation')='repeatable read'
 AND pg_catalog.current_setting('search_path')='pg_catalog'
 AND pg_catalog.current_setting('statement_timeout')::interval > interval '0 seconds'
 AND pg_catalog.current_setting('statement_timeout')::interval <= interval '3 seconds'
 AND pg_catalog.current_setting('lock_timeout')::interval > interval '0 seconds'
 AND pg_catalog.current_setting('lock_timeout')::interval <= interval '1 second'
 AND pg_catalog.current_setting('idle_in_transaction_session_timeout')::interval > interval '0 seconds'
 AND pg_catalog.current_setting('idle_in_transaction_session_timeout')::interval <= interval '5 seconds'`).Scan(&bounded); err != nil || !bounded {
		return nil, unavailable
	}
	tables := [...]string{"organizations", "whatsapp_accounts", "whatsapp_coexistence_states", "whatsapp_identity_review_holds", "whatsapp_identity_review_members", "inbound_events", "channel_accounts"}
	result := make([]IdentityPrerequisiteVisibility, 0, len(tables))
	for i, table := range tables {
		if ctx.Err() != nil || tx.Conn().PgConn().TxStatus() != 'T' {
			return nil, unavailable
		}
		var err error
		if i == 0 {
			err = planSeedTables(ctx, tx, table)
		} else {
			err = planSeedTenantTable(ctx, tx, table)
		}
		// A SQL error aborts the transaction. Do not disguise it as a series of
		// independent visibility refusals or publish a partially observed report.
		if ctx.Err() != nil || tx.Conn().PgConn().TxStatus() != 'T' {
			return nil, unavailable
		}
		result = append(result, IdentityPrerequisiteVisibility{Table: table, GuardPassed: err == nil})
	}
	return result, nil
}

// ValidateMediaReferenceVisibility checks the closed media inventory relation
// set using the canonical owner, RLS and dependency validators. It reads only
// catalog metadata. The separate inventory gateway owns the physical read-only
// snapshot, locks, selector admission, pagination and connection disposal.
// Keeping this uncalled adapter in the existing file adds no package imports
// or initialization to the migration path.
func ValidateMediaReferenceVisibility(ctx context.Context, tx pgx.Tx) error {
	if ctx == nil || ctx.Err() != nil || tx == nil || tx.Conn() == nil || tx.Conn().PgConn().TxStatus() != 'T' {
		return errPlanSeedUnavailable
	}
	if _, ok := ctx.Deadline(); !ok {
		return errPlanSeedUnavailable
	}
	tables := [...]string{"organizations", "whatsapp_accounts", "channel_accounts", "whatsapp_coexistence_states",
		"messages", "message_parts", "bulk_message_campaigns", "call_logs", "inbound_events",
		"ivr_flows", "catalog_products", "contact_identities", "resellers", "recovery_checkpoints"}
	for _, table := range tables {
		if ctx.Err() != nil || tx.Conn().PgConn().TxStatus() != 'T' {
			return errPlanSeedUnavailable
		}
		var err error
		if table == "organizations" || table == "resellers" {
			err = planSeedTables(ctx, tx, table)
		} else {
			err = planSeedTenantTable(ctx, tx, table)
		}
		if err != nil {
			return errPlanSeedUnavailable
		}
	}
	return nil
}

// ValidateSeedDiagnosticSession rechecks the same native-owner contract as
// ObserveSeedDiagnostic around additional read-only observations.
func ValidateSeedDiagnosticSession(ctx context.Context, tx pgx.Tx) error {
	return seedDiagnosticSession(ctx, tx)
}

// ValidateExportRoleVisibility and ValidateExportAssignmentVisibility use
// the existing closed table list. Neither admits caller-selected relations.
func ValidateExportRoleVisibility(ctx context.Context, tx pgx.Tx) error {
	if ctx == nil || tx == nil {
		return errPlanSeedUnavailable
	}
	return planSeedTables(ctx, tx, "custom_roles", "role_permissions")
}

// ValidateExportAssignmentVisibility covers the fixed assignment dependencies.
func ValidateExportAssignmentVisibility(ctx context.Context, tx pgx.Tx) error {
	if ctx == nil || tx == nil {
		return errPlanSeedUnavailable
	}
	return planSeedTables(ctx, tx, "users", "resellers", "reseller_members", "organizations")
}

// ValidateExportOrganization admits exactly one ordinary organization in
// the same snapshot used for the role lookup. Call after ObserveSeedDiagnostic
// has proved complete organization visibility. SQL and marker names stay here.
func ValidateExportOrganization(ctx context.Context, tx pgx.Tx, organization string) error {
	if ctx == nil || tx == nil || ctx.Err() != nil || organization == "" {
		return errPlanSeedUnavailable
	}
	const eligible = `SELECT pg_catalog.count(*) = 1
    FROM ONLY public.organizations o
    WHERE ` + planOrdinaryOrganization + ` AND o.id=$4::text::uuid`
	var ok bool
	args := append(planOrganizationArgs(), organization)
	if err := tx.QueryRow(ctx, eligible, args...).Scan(&ok); err != nil || !ok {
		return errPlanSeedUnavailable
	}
	return nil
}
