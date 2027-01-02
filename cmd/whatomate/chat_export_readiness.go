package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/shridarpatil/whatomate/internal/database"
	"github.com/shridarpatil/whatomate/internal/models"
)

// This is a read-only inventory. A verified command exit cannot authorize
// a role change, a data migration or a download. No target names or IDs
// are printed. An operator pairs the receipt with the private run request.
type exportCheckTarget struct {
	Run, Organization, Role, Staff uuid.UUID
	Host, Port, Database, Owner    string
	AdminRoster                    string
}

const exportCheckEnv = "REREPLY_EXPORT_CHECK__"

func exportCheckInput(get func(string) string) (exportCheckTarget, *pgx.ConnConfig, bool) {
	var empty exportCheckTarget
	v := func(key string) string { return get(exportCheckEnv + key) }
	t := exportCheckTarget{Host: v("HOST"), Port: v("PORT"), Database: v("DATABASE"), Owner: v("OWNER")}
	seen := make(map[uuid.UUID]bool)
	for _, field := range []struct {
		key string
		id  *uuid.UUID
	}{
		{"RUN", &t.Run}, {"ORGANIZATION", &t.Organization}, {"ROLE", &t.Role}, {"STAFF", &t.Staff},
	} {
		raw := v(field.key)
		id, err := uuid.Parse(raw)
		if err != nil || id == uuid.Nil || id.String() != raw || seen[id] {
			return empty, nil, false
		}
		seen[id] = true
		*field.id = id
	}
	if t.Run.Version() != 4 || t.Run.Variant() != uuid.RFC4122 {
		return empty, nil, false
	}
	t.AdminRoster = v("ADMIN_ROSTER_SHA256")
	// An independent, run-bound global administrator roster is mandatory.
	if len(t.AdminRoster) != sha256.Size*2 {
		return empty, nil, false
	}
	digest, err := hex.DecodeString(t.AdminRoster)
	if err != nil || hex.EncodeToString(digest) != t.AdminRoster {
		return empty, nil, false
	}
	// A job supplies one explicit owner URL and a separately reviewed
	// endpoint. Never fall through to a default database, file or migration URL.
	raw := get("WHATOMATE_DATABASE__URL")
	u, err := url.Parse(raw)
	if err != nil || (u.Scheme != "postgres" && u.Scheme != "postgresql") || u.User == nil ||
		u.Fragment != "" || t.Host == "" || t.Port == "" || t.Database == "" || t.Owner == "" ||
		u.Host != net.JoinHostPort(t.Host, t.Port) || u.User.Username() != t.Owner || u.Path != "/"+t.Database ||
		strings.ContainsAny(t.Host, ",/\\") {
		return empty, nil, false
	}
	q, err := url.ParseQuery(u.RawQuery)
	if err != nil {
		return empty, nil, false
	}
	for name, values := range q {
		if len(values) != 1 || values[0] == "" {
			return empty, nil, false
		}
		switch name {
		case "sslmode", "connect_timeout", "sslrootcert":
		default:
			return empty, nil, false
		}
	}
	switch q.Get("sslmode") {
	case "require", "verify-ca", "verify-full":
	case "disable":
		ip := net.ParseIP(t.Host)
		if ip == nil || !ip.IsLoopback() {
			return empty, nil, false
		}
	default:
		return empty, nil, false
	}
	cfg, err := pgx.ParseConfig(raw)
	if err != nil || cfg.Host != t.Host || strconv.Itoa(int(cfg.Port)) != t.Port || cfg.Database != t.Database ||
		cfg.User != t.Owner || len(cfg.Fallbacks) != 0 || (q.Get("sslmode") != "disable" && cfg.TLSConfig == nil) {
		return empty, nil, false
	}
	return t, cfg, true
}

func (t exportCheckTarget) binding() string {
	// Canonical ordered array, UTF-8 JSON without a trailing newline.
	fields := []string{"rereply.chat-export-check.v3", t.Run.String(), t.Host, t.Port,
		t.Database, t.Owner, t.Organization.String(), t.Role.String(), t.Staff.String(), t.AdminRoster}
	b, _ := json.Marshal(fields)
	digest := sha256.Sum256(b)
	return hex.EncodeToString(digest[:])
}

type exportCheckReport struct {
	Version          int    `json:"version"`
	Purpose          string `json:"purpose"`
	Binding          string `json:"request_sha256"`
	SessionMatch     bool   `json:"session_before_after_match"`
	Disposed         bool   `json:"session_disposed"`
	DiagnosticOnly   bool   `json:"diagnostic_only"`
	Writes           bool   `json:"writes"`
	Permission       string `json:"permission_state"`
	Next             string `json:"review"`
	HomeRoles        int64  `json:"home_role_users"`
	WorkspaceLinks   int64  `json:"workspace_links"`
	References       int64  `json:"unique_references"`
	StaffActive      bool   `json:"selected_member_active"`
	Others           int64  `json:"other_active_members"`
	Admins           int64  `json:"active_platform_admins"`
	Contacts         bool   `json:"contacts_read"`
	Conversations    bool   `json:"conversations_read"`
	Chat             bool   `json:"chat_read"`
	System           bool   `json:"system_role"`
	Default          bool   `json:"default_role"`
	Links            int64  `json:"all_role_links"`
	Selected         int64  `json:"selected_role_links"`
	Missing          int    `json:"other_missing_permissions"`
	Conflicts        int    `json:"other_deleted_conflicts"`
	AdminRosterMatch bool   `json:"admin_roster_match"`
}

func exportCheckReview(t exportCheckTarget, v ChatExportRoleImpact, rosterMatch bool) exportCheckReport {
	c := v.Catalog
	r := exportCheckReport{Version: 3, AdminRosterMatch: rosterMatch, Purpose: "chat_export_readiness", Binding: t.binding(),
		SessionMatch: true, Disposed: true, DiagnosticOnly: true,
		HomeRoles: v.HomeRoleUsers, WorkspaceLinks: v.WorkspaceLinks, References: v.UniqueReferences,
		StaffActive: v.ExpectedActiveMember, Others: v.OtherActiveMembers, Admins: v.ActivePlatformAdmins,
		Contacts: v.ContactsRead, Conversations: v.ConversationsRead, Chat: c.ChatRead,
		System: c.SystemRole, Default: c.DefaultRole,
		Links: c.AllRoleLinks, Selected: c.SelectedRoleLinks, Missing: c.OtherMissing, Conflicts: c.OtherConflicts,
		Permission: "missing", Next: "reconcile"}
	if c.ArchivedRows != 0 {
		r.Permission = "archived"
		return r
	}
	if c.ActiveRows == 1 && c.IdentityValid {
		r.Permission = "active"
	}
	// A conversations reader may also export native Inbox history when
	// omnichannel is enabled. This check does not inspect entitlements.
	if !rosterMatch || r.System || r.Default || !r.Chat || !r.StaffActive || r.Others != 0 || r.References != 1 ||
		r.Contacts || r.Conversations || r.Links != r.Selected {
		return r
	}
	switch {
	case r.Permission == "missing":
		r.Next = "review_missing_key"
	case r.Selected != 0:
		r.Next = "review_prior_link"
	default:
		r.Next = "review_role"
	}
	return r
}

// The roster is independently reviewed. Its digest is scoped to this run.
// Stream the canonical JSON array in UUID order so no identifiers are logged
// or retained in the report. Only fixed ASCII labels and UUIDs are encoded.
func matchesExportAdmins(ctx context.Context, tx pgx.Tx, t exportCheckTarget, expected int64) (bool, error) {
	rows, err := tx.Query(ctx, `SELECT u.id::text FROM ONLY public.users AS u
		WHERE is_super_admin AND is_active AND deleted_at IS NULL ORDER BY u.id`)
	if err != nil {
		return false, err
	}
	defer rows.Close()
	digest := sha256.New()
	_, _ = io.WriteString(digest, `["rereply.chat-export-admins.v1","`+t.Run.String()+`"`)
	var count int64
	var previous string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			return false, err
		}
		// public.users.id is a UUID. Reject invalid or repeated identities.
		u, err := uuid.Parse(id)
		if err != nil || u == uuid.Nil || u.String() != id || id <= previous {
			return false, exportObservationUnavailable()
		}
		_, _ = io.WriteString(digest, `,"`+id+`"`)
		previous = id
		count++
	}
	if rows.Err() != nil || count != expected {
		return false, exportObservationUnavailable()
	}
	_, _ = io.WriteString(digest, "]")
	return t.AdminRoster == hex.EncodeToString(digest.Sum(nil)), nil
}

func captureExportCheck(ctx context.Context, d planDeadline, cfg *pgx.ConnConfig, t exportCheckTarget) (v exportCheckReport, err error) {
	var zero exportCheckReport
	unavailable := errors.New("export check unavailable")
	conn, tx, openErr := openPlanSession(ctx, cfg)
	defer func() {
		if !disposePlanSession(d, conn, tx, false).complete() || err != nil {
			v, err = zero, unavailable
		}
	}()
	if openErr != nil {
		return zero, unavailable
	}
	witness := func() (planSelfIdentity, bool) {
		if _, e := tx.Exec(ctx, "SELECT pg_catalog.pg_stat_clear_snapshot()"); e != nil {
			return planSelfIdentity{}, false
		}
		s, e := readPlanSelf(ctx, tx, database.SeedDiagnosticApplication, t.Owner, false)
		return s, e == nil && !s.superuser && s.database == t.Database && uint32(s.pid) == conn.PgConn().PID() && d.alive(ctx)
	}
	before, ok := witness()
	if !ok {
		return zero, unavailable
	}
	impact, err := ObserveChatExportRoleImpact(ctx, tx, t.Organization, t.Role, t.Staff)
	if err != nil {
		return zero, unavailable
	}
	// Use the same read-only repeatable-read snapshot as the counts.
	match, err := matchesExportAdmins(ctx, tx, t, impact.ActivePlatformAdmins)
	if err != nil {
		return zero, unavailable
	}
	v = exportCheckReview(t, impact, match)
	after, ok := witness()
	if !ok || !samePlanSelf(before, after) {
		return zero, unavailable
	}
	return v, nil
}

func runExportCheck(parent context.Context, args []string, get func(string) string, out, errOut io.Writer) int {
	fail := func() int { _, _ = io.WriteString(errOut, "chat-export-readiness:unavailable\n"); return 1 }
	if len(args) != 0 {
		_, _ = io.WriteString(errOut, "chat-export-readiness:invalid-arguments\n")
		return 2
	}
	d, ok := newPlanDeadline(parent, time.Now())
	if !ok || get == nil {
		return fail()
	}
	ctx, stop := context.WithDeadline(parent, d.workAt)
	defer stop()
	t, parsed, ok := exportCheckInput(get)
	if !ok {
		return fail()
	}
	cfg, err := seedDiagnosticConfig(parsed, d, ctx)
	if err != nil {
		return fail()
	}
	v, err := captureExportCheck(ctx, d, cfg, t)
	if err != nil || parent.Err() != nil || !time.Now().Before(d.finalAt) {
		return fail()
	}
	b, err := json.Marshal(v)
	if err != nil || len(b)+1 > 2048 || parent.Err() != nil || !time.Now().Before(d.finalAt) {
		return fail()
	}
	n, err := out.Write(append(b, '\n'))
	if err != nil || n != len(b)+1 {
		return fail()
	}
	return 0
}

// The subcommand exposes no partial observation or database error detail.
func exportObservationUnavailable() error { return errors.New("seed observation unavailable") }

// ChatExportReadiness is an inventory, never an authorization. It excludes
// identifiers, permission text, members and conversation data. IdentityValid
// describes row shape in this snapshot, not the identity's provenance.
// AllRoleLinks includes links to archived records. Counts can describe a
// workspace that must stay disabled. A missing row does not permit installation.
type ChatExportReadiness struct {
	ActiveRows, ArchivedRows                         int64
	AllRoleLinks, SelectedRoleLinks                  int64
	ChatRead, SystemRole, DefaultRole, IdentityValid bool
	OtherMissing, OtherConflicts                     int
}

// Check the same fixed history witnesses as the v0 rehearsal. In particular,
// the catalog snapshot's format version is not a database version probe.
const chatExportHistoryAbsent = `SELECT
    pg_catalog.to_regclass('public.rereply_schema_state') IS NULL
    AND pg_catalog.to_regclass('public.rereply_data_steps') IS NULL
    AND NOT EXISTS (
        SELECT FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN
          ('rereply_schema_catalog_version','rereply_schema_state_monotonic'))`

// The role lookup and every role-specific predicate use the selected role in
// the selected organization. The global exposure count deliberately includes
// every referencing link, including those outside the selected organization.
const chatExportExposure = `WITH selected AS (
    SELECT r.id, r.is_system, r.is_default
    FROM ONLY public.custom_roles r
    WHERE r.organization_id=$1::text::uuid AND r.id=$2::text::uuid AND r.deleted_at IS NULL
), export_rows AS (
    SELECT p.id,p.deleted_at,p.created_at,p.updated_at
    FROM ONLY public.permissions p
    WHERE p.resource='chat' AND p.action='export'
), links AS (
    SELECT rp.custom_role_id
    FROM ONLY public.role_permissions rp
    JOIN export_rows k ON k.id=rp.permission_id
)
SELECT
    (SELECT pg_catalog.count(*) FROM selected),
    (SELECT pg_catalog.count(*) FROM export_rows WHERE deleted_at IS NULL),
    (SELECT pg_catalog.count(*) FROM export_rows WHERE deleted_at IS NOT NULL),
    (SELECT pg_catalog.count(*) FROM links),
    (SELECT pg_catalog.count(*) FROM links WHERE custom_role_id=s.id),
    EXISTS(
       SELECT FROM ONLY public.role_permissions rp
       JOIN ONLY public.permissions p ON p.id=rp.permission_id
       WHERE rp.custom_role_id=s.id AND p.deleted_at IS NULL
         AND p.resource='chat' AND p.action='read'),
    s.is_system, s.is_default,
    EXISTS(
       SELECT FROM export_rows k
       WHERE k.deleted_at IS NULL AND k.id<>'00000000-0000-0000-0000-000000000000'::uuid
         AND pg_catalog.isfinite(k.created_at) AND pg_catalog.isfinite(k.updated_at)
         AND k.created_at<=k.updated_at
         AND (SELECT pg_catalog.count(*) FROM ONLY public.permissions p WHERE p.id=k.id)=1)
FROM selected s`

// ObserveChatExportReadiness compares one ordinary workspace role with the
// candidate permission catalog before any versioned setup. The caller supplies
// a fresh diagnostic session and handles rollback, disposal and target checks.
// OtherMissing includes the subset counted by OtherConflicts. Never consume
// a zero report without checking the error.
func ObserveChatExportReadiness(ctx context.Context, tx pgx.Tx, organization, role uuid.UUID) (ChatExportReadiness, error) {
	var zero ChatExportReadiness
	if organization == uuid.Nil || role == uuid.Nil || database.ValidateSeedDiagnosticSession(ctx, tx) != nil {
		return zero, exportObservationUnavailable()
	}
	var absent bool
	if err := tx.QueryRow(ctx, chatExportHistoryAbsent).Scan(&absent); err != nil || !absent {
		return zero, exportObservationUnavailable()
	}
	if err := database.ValidateExportRoleVisibility(ctx, tx); err != nil {
		return zero, exportObservationUnavailable()
	}
	report, err := database.ObserveSeedDiagnostic(ctx, tx)
	if err != nil || !report.CompleteVisibility || !report.DiagnosticOnly || report.Writes || report.Permissions.ExpectedCount != 142 {
		return zero, exportObservationUnavailable()
	}
	// A same-size replacement cannot stand in for the compiled Export key.
	var exportKeys int
	for _, key := range models.DefaultPermissions() {
		if key.Resource == "chat" && key.Action == "export" {
			exportKeys++
		}
	}
	if exportKeys != 1 {
		return zero, exportObservationUnavailable()
	}
	// With the session fixed at repeatable read, exactly one eligible
	// organization and exactly one matching role are equivalent to one
	// row from their inner join. The organization predicate stays private.
	if database.ValidateExportOrganization(ctx, tx, organization.String()) != nil {
		return zero, exportObservationUnavailable()
	}
	var result ChatExportReadiness
	var n int64
	err = tx.QueryRow(ctx, chatExportExposure, organization.String(), role.String()).Scan(&n, &result.ActiveRows, &result.ArchivedRows,
		&result.AllRoleLinks, &result.SelectedRoleLinks, &result.ChatRead, &result.SystemRole, &result.DefaultRole, &result.IdentityValid)
	if err != nil || n != 1 || result.ActiveRows+result.ArchivedRows > 1 || result.SelectedRoleLinks > 1 ||
		result.SelectedRoleLinks > result.AllRoleLinks || result.IdentityValid != (result.ActiveRows == 1) ||
		(result.ActiveRows+result.ArchivedRows == 0 && result.AllRoleLinks != 0) {
		return zero, exportObservationUnavailable()
	}

	// Cross-check Export independently of the role and link joins in this
	// same snapshot, including the distinction between absent and retired.
	const keyCounts = `SELECT
        pg_catalog.count(*) FILTER (WHERE deleted_at IS NULL),
        pg_catalog.count(*) FILTER (WHERE deleted_at IS NOT NULL)
        FROM ONLY public.permissions WHERE resource='chat' AND action='export'`
	var active, archived int64
	if err := tx.QueryRow(ctx, keyCounts).Scan(&active, &archived); err != nil ||
		active != result.ActiveRows || archived != result.ArchivedRows || database.ValidateSeedDiagnosticSession(ctx, tx) != nil {
		return zero, exportObservationUnavailable()
	}
	// Compare the targeted observation with the complete seed predicate
	// under the same repeatable-read snapshot.
	missing, conflict := false, false
	for _, key := range report.Permissions.Missing {
		if key.Resource == "chat" && key.Action == "export" {
			if missing {
				return zero, exportObservationUnavailable()
			}
			missing, conflict = true, key.DeletedConflict
			continue
		}
		result.OtherMissing++
		if key.DeletedConflict {
			result.OtherConflicts++
		}
	}
	if missing != (result.ActiveRows == 0) || conflict != (result.ArchivedRows == 1) || database.ValidateSeedDiagnosticSession(ctx, tx) != nil {
		return zero, exportObservationUnavailable()
	}
	return result, nil
}

// ChatExportRoleImpact is diagnostic only. The home-role count reproduces
// the previous roles.go user_count. Workspace assignments are independently observed.
// Neither field represents authorization to change a role or to export data.
type ChatExportRoleImpact struct {
	Catalog                                               ChatExportReadiness
	HomeRoleUsers, WorkspaceLinks, UniqueReferences       int64
	ForeignReferences, DuplicateMemberships               int64
	ExpectedActiveMember, ContactsRead, ConversationsRead bool
	ActivePlatformAdmins, OtherActiveMembers              int64
}

// user_organizations is outside the fixed planSeedTables vocabulary. Verify
// this one ordinary owner table locally, without widening the plan reader.
const exportMembershipVisibility = `SELECT c.relkind='r' AND c.relpersistence='p'
 AND c.relowner=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=current_user)
 AND pg_catalog.has_table_privilege(current_user,c.oid,'SELECT')
 AND NOT c.relrowsecurity AND NOT c.relforcerowsecurity
 AND NOT EXISTS(SELECT FROM pg_catalog.pg_policy p WHERE p.polrelid=c.oid)
 AND NOT EXISTS(SELECT FROM pg_catalog.pg_inherits i WHERE i.inhparent=c.oid OR i.inhrelid=c.oid)
 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='public' AND c.relname='user_organizations'`

// Keep nondeleted assignments even when a member is inactive. A suspended
// member may return. Count the union by person, including stale membership
// references that have no live user. The active subset requires a valid
// selected workspace membership, irrespective of the user's home workspace.
// Active platform admins are counted separately. This is not a grant.
const exportMembershipImpact = `WITH selected AS (
    SELECT $1::text::uuid AS org, $2::text::uuid AS role_id, $3::text::uuid AS staff
), home AS (
    SELECT u.id,u.organization_id FROM ONLY public.users u, selected s
    WHERE u.role_id=s.role_id AND u.deleted_at IS NULL
), assigned AS (
    SELECT m.user_id,m.organization_id,m.source,m.reseller_member_id
    FROM ONLY public.user_organizations m, selected s
    WHERE m.role_id=s.role_id AND m.deleted_at IS NULL
), people AS (
    SELECT id FROM home UNION SELECT user_id FROM assigned
), active_staff AS (
    SELECT DISTINCT m.user_id FROM assigned m JOIN ONLY public.users u ON u.id=m.user_id, selected s
    WHERE m.organization_id=s.org
      AND u.deleted_at IS NULL AND u.is_active AND NOT u.is_super_admin
      AND (m.source IN ('','direct') OR (m.source='reseller' AND EXISTS (
          SELECT FROM ONLY public.reseller_members rm
          JOIN ONLY public.resellers r ON r.id=rm.reseller_id AND r.deleted_at IS NULL
          JOIN ONLY public.organizations o ON o.reseller_id=r.id AND o.deleted_at IS NULL
          WHERE rm.id=m.reseller_member_id AND rm.user_id=m.user_id
            AND o.id=s.org AND rm.is_active AND rm.deleted_at IS NULL
            AND rm.role IN ('owner','admin') AND r.status='active'
      )))
)
SELECT (SELECT count(*) FROM home),
       (SELECT count(*) FROM assigned WHERE organization_id=s.org),
       (SELECT count(*) FROM people),
       (SELECT count(*) FROM home WHERE organization_id IS DISTINCT FROM s.org)
         + (SELECT count(*) FROM assigned WHERE organization_id IS DISTINCT FROM s.org),
       (SELECT count(*) FROM assigned m WHERE m.organization_id=s.org AND
           (SELECT count(*) FROM ONLY public.user_organizations q
            WHERE q.organization_id=s.org AND q.user_id=m.user_id AND q.deleted_at IS NULL) <> 1),
       EXISTS (SELECT FROM active_staff WHERE user_id=s.staff),
       (SELECT count(*) FROM active_staff WHERE user_id<>s.staff),
       EXISTS (
          SELECT FROM ONLY public.role_permissions rp
          JOIN ONLY public.permissions p ON p.id=rp.permission_id
          WHERE rp.custom_role_id=s.role_id AND p.deleted_at IS NULL
            AND p.resource='contacts' AND p.action='read'
       ),
       EXISTS (
          SELECT FROM ONLY public.role_permissions rp
          JOIN ONLY public.permissions p ON p.id=rp.permission_id
          WHERE rp.custom_role_id=s.role_id AND p.deleted_at IS NULL
            AND p.resource='conversations' AND p.action='read'
       ),
       (SELECT count(*) FROM ONLY public.users u
          WHERE u.is_super_admin AND u.is_active AND u.deleted_at IS NULL)
FROM selected s`

// ObserveChatExportRoleImpact attaches assignment visibility to the exact
// 142-key diagnostic snapshot. The caller supplies the independently approved
// target, checks provenance and disposes of the session before using evidence.
// An error invalidates all fields. The witness cannot authorize a grant.
func ObserveChatExportRoleImpact(ctx context.Context, tx pgx.Tx, org, role, staff uuid.UUID) (ChatExportRoleImpact, error) {
	var zero ChatExportRoleImpact
	if ctx == nil || tx == nil || staff == uuid.Nil || org == uuid.Nil || role == uuid.Nil {
		return zero, exportObservationUnavailable()
	}
	catalog, err := ObserveChatExportReadiness(ctx, tx, org, role)
	if err != nil || database.ValidateExportAssignmentVisibility(ctx, tx) != nil {
		return zero, exportObservationUnavailable()
	}
	var visible bool
	if err := tx.QueryRow(ctx, exportMembershipVisibility).Scan(&visible); err != nil || !visible {
		return zero, exportObservationUnavailable()
	}
	out := ChatExportRoleImpact{Catalog: catalog}
	err = tx.QueryRow(ctx, exportMembershipImpact, org.String(), role.String(), staff.String()).Scan(
		&out.HomeRoleUsers, &out.WorkspaceLinks, &out.UniqueReferences,
		&out.ForeignReferences, &out.DuplicateMemberships, &out.ExpectedActiveMember, &out.OtherActiveMembers,
		&out.ContactsRead, &out.ConversationsRead, &out.ActivePlatformAdmins)
	if err != nil || out.DuplicateMemberships != 0 || out.ForeignReferences != 0 ||
		out.UniqueReferences < out.HomeRoleUsers || out.UniqueReferences < out.WorkspaceLinks ||
		out.UniqueReferences > out.HomeRoleUsers+out.WorkspaceLinks ||
		out.OtherActiveMembers > out.WorkspaceLinks || (out.ExpectedActiveMember && out.WorkspaceLinks <= out.OtherActiveMembers) || database.ValidateSeedDiagnosticSession(ctx, tx) != nil {
		return zero, exportObservationUnavailable()
	}
	return out, nil
}
