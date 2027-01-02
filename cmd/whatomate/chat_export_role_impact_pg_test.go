package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net"
	"net/url"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/shridarpatil/whatomate/internal/database"
	"github.com/stretchr/testify/require"
)

type exportShortWriter struct{}

func (exportShortWriter) Write(p []byte) (int, error) { return len(p) - 1, nil }

// The shared loopback PG17 harness creates and drops a random database and
// owner. Both sessions below use that generated owner. TEST_DATABASE_URL is
// never used as an observation target or as the destination of fixture writes.
func TestChatExportRoleImpactPG17(t *testing.T) {
	f, cfg := newSeedDiagnosticFixture(t)
	parent, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()

	parsed, err := pgx.ParseConfig(cfg.URL)
	planPGOK(t, err, "parse generated owner configuration")
	require.True(t, parsed.Database == f.database && parsed.User == f.owner)
	writer, err := pgx.ConnectConfig(parent, parsed.Copy())
	planPGOK(t, err, "open generated fixture writer")
	defer func() {
		ctx, stop := context.WithTimeout(context.Background(), 5*time.Second)
		defer stop()
		planPGOK(t, writer.Close(ctx), "dispose generated fixture writer")
	}()
	const ownerCheck = `SELECT current_database()::text=$1 AND current_user::text=$2
 AND current_user=session_user AND current_setting('server_version_num')::integer/10000=17`
	var owned bool
	err = writer.QueryRow(parent, ownerCheck, f.database, f.owner).Scan(&owned)
	planPGOK(t, err, "identify generated fixture writer")
	require.True(t, owned)
	setup := func(sql string, args ...any) {
		t.Helper()
		_, err := writer.Exec(parent, sql, args...)
		planPGOK(t, err, "prepare generated export state")
	}
	setup(`ALTER TABLE public.permissions
 ADD COLUMN id uuid DEFAULT pg_catalog.gen_random_uuid(),
 ADD COLUMN description text DEFAULT 'synthetic permission',
 ADD COLUMN created_at timestamptz DEFAULT '2026-01-01 00:00:00+00',
 ADD COLUMN updated_at timestamptz DEFAULT '2026-01-02 00:00:00+00';
ALTER TABLE public.organizations ADD COLUMN settings jsonb NOT NULL DEFAULT '{}'::jsonb;
CREATE TABLE public.custom_roles(
 id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES public.organizations(id),
 is_system boolean NOT NULL DEFAULT false, is_default boolean NOT NULL DEFAULT false, deleted_at timestamptz
);
CREATE TABLE public.role_permissions(
 custom_role_id uuid NOT NULL REFERENCES public.custom_roles(id),
 permission_id uuid NOT NULL, PRIMARY KEY(custom_role_id, permission_id)
);
UPDATE public.permissions SET description='Export chat conversations' WHERE resource='chat' AND action='export';`)
	var permissions int
	planPGOK(t, writer.QueryRow(parent, "SELECT count(*) FROM public.permissions").Scan(&permissions), "check compiled permissions")
	require.Equal(t, 142, permissions)
	org, otherOrg, role, otherRole := uuid.New(), uuid.New(), uuid.New(), uuid.New()
	setup(`INSERT INTO public.organizations(id,reseller_id)
 SELECT $1::uuid,id FROM public.resellers UNION ALL SELECT $2::uuid,id FROM public.resellers`, org, otherOrg)
	setup(`INSERT INTO public.custom_roles(id,organization_id) VALUES ($1,$2), ($3,$4)`, role, org, otherRole, otherOrg)
	const link = `INSERT INTO public.role_permissions(custom_role_id,permission_id)
 SELECT $1::uuid,id FROM public.permissions WHERE resource='chat' AND action=$2`
	const unlink = `DELETE FROM public.role_permissions rp USING public.permissions p
 WHERE rp.custom_role_id=$1 AND rp.permission_id=p.id AND p.resource='chat' AND p.action=$2`
	setup(link, role, "read")

	// Use the existing diagnostic transaction policy for every observation.
	// Closing the transaction also releases DDL locks before the next mutation.
	session := func(isolation pgx.TxIsoLevel, check func(context.Context, pgx.Tx)) {
		t.Helper()
		d, ok := newPlanDeadline(parent, time.Now())
		require.True(t, ok)
		ctx, stop := context.WithDeadline(parent, d.workAt)
		defer stop()
		observer, err := seedDiagnosticConfig(parsed, d, ctx)
		planPGOK(t, err, "configure generated observer")
		conn, tx, err := openPlanSession(ctx, observer)
		defer func() { require.True(t, disposePlanSession(d, conn, tx, false).complete()) }()
		planPGOK(t, err, "open generated observer")
		require.NotEqual(t, writer.PgConn().PID(), conn.PgConn().PID())
		if isolation == pgx.ReadCommitted {
			// Keep this negative control read-only while weakening only isolation.
			_, err = tx.Exec(ctx, "SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
			planPGOK(t, err, "prepare read-committed control")
		}
		var isolated bool
		err = tx.QueryRow(ctx, ownerCheck+` AND current_setting('transaction_isolation')=$3
 AND current_setting('transaction_read_only')='on'`, f.database, f.owner, string(isolation)).Scan(&isolated)
		planPGOK(t, err, "check generated observer isolation")
		require.True(t, isolated)
		check(ctx, tx)
	}
	setup(`ALTER TABLE public.users ADD COLUMN role_id uuid, ADD COLUMN organization_id uuid;
ALTER TABLE public.reseller_members ADD COLUMN id uuid DEFAULT pg_catalog.gen_random_uuid();
CREATE TABLE public.user_organizations(
 user_id uuid NOT NULL,organization_id uuid NOT NULL,role_id uuid,
 source text NOT NULL DEFAULT 'direct',reseller_member_id uuid,deleted_at timestamptz
);`)
	selected, second, platform := uuid.New(), uuid.New(), uuid.New()
	// A member has a different role in their home workspace. Exactly the
	// assignment pattern used by prepareJointRoleProof in the one-key fixture.
	setup(`INSERT INTO public.users(id,organization_id,role_id,is_active,is_super_admin)
    VALUES ($1,$2,$3,true,false),($4,$2,$3,true,false),($5,$2,NULL,true,true)`,
		selected, otherOrg, otherRole, second, platform)
	const assign = `INSERT INTO public.user_organizations(user_id,organization_id,role_id) VALUES ($1,$2,$3)`
	setup(assign, selected, otherOrg, otherRole)
	setup(assign, selected, org, role)

	observe := func(ctx context.Context, tx pgx.Tx, want ChatExportRoleImpact) {
		t.Helper()
		got, err := ObserveChatExportRoleImpact(ctx, tx, org, role, selected)
		planPGOK(t, err, "observe synthetic role assignments")
		require.Equal(t, want, got)
	}
	expect := func(want ChatExportRoleImpact) {
		t.Helper()
		session(pgx.RepeatableRead, func(ctx context.Context, tx pgx.Tx) { observe(ctx, tx, want) })
	}
	reject := func(isolation pgx.TxIsoLevel, workspace, member uuid.UUID) {
		t.Helper()
		session(isolation, func(ctx context.Context, tx pgx.Tx) {
			got, err := ObserveChatExportRoleImpact(ctx, tx, workspace, role, member)
			require.True(t, err != nil)
			require.Equal(t, ChatExportRoleImpact{}, got)
		})
	}
	initial := ChatExportRoleImpact{
		Catalog:        ChatExportReadiness{ActiveRows: 1, IdentityValid: true, ChatRead: true},
		WorkspaceLinks: 1, UniqueReferences: 1, ExpectedActiveMember: true, ActivePlatformAdmins: 1,
	}
	// The draft's original role counter would report zero here.
	expect(initial)
	// Exercise the same command as main on the fixture's generated owner.
	// The operator supplies a second explicit binding, not an arbitrary DSN flag.
	runID := uuid.New()
	// CI uses localhost. Bind the diagnostic to the actual peer of the
	// generated owner session without allowing hostnames in the command.
	originalURL := cfg.URL
	endpoint, parseErr := url.Parse(originalURL)
	require.True(t, parseErr == nil && endpoint != nil)
	host, port := endpoint.Hostname(), endpoint.Port()
	peer, tcp := writer.PgConn().Conn().RemoteAddr().(*net.TCPAddr)
	require.True(t, tcp && peer != nil && peer.Zone == "" && peer.IP.IsLoopback())
	peerHost := peer.IP.String()
	require.True(t, (peerHost == "127.0.0.1" || peerHost == "::1") &&
		(host == "localhost" || host == peerHost) && port != "" &&
		endpoint.Host == net.JoinHostPort(host, port) && peer.String() == net.JoinHostPort(peerHost, port))
	if host == "localhost" {
		endpoint.Host = peer.String()
		cfg.URL = endpoint.String()
	}
	values := map[string]string{
		"WHATOMATE_DATABASE__URL":       cfg.URL,
		exportCheckEnv + "RUN":          runID.String(),
		exportCheckEnv + "HOST":         endpoint.Hostname(),
		exportCheckEnv + "PORT":         endpoint.Port(),
		exportCheckEnv + "DATABASE":     f.database,
		exportCheckEnv + "OWNER":        f.owner,
		exportCheckEnv + "ORGANIZATION": org.String(),
		exportCheckEnv + "ROLE":         role.String(),
		exportCheckEnv + "STAFF":        selected.String(),
	}
	get := func(k string) string { return values[k] }
	command := func(state, next string, staff bool, other int64) exportCheckReport {
		t.Helper()
		var out, stderr bytes.Buffer
		code := runExportCheck(parent, nil, get, &out, &stderr)
		require.Equal(t, 0, code)
		require.True(t, stderr.Len() == 0 && out.Len() > 1 && out.Len() <= 2048 && bytes.Count(out.Bytes(), []byte{'\n'}) == 1 && out.Bytes()[out.Len()-1] == '\n')
		for _, s := range []string{org.String(), otherOrg.String(), role.String(), selected.String(), second.String(), platform.String(), runID.String(), f.database, f.owner, host, endpoint.Hostname(), originalURL, cfg.URL, "synthetic_owner_"} {
			require.False(t, bytes.Contains(out.Bytes(), []byte(s)))
		}
		digest := get(exportCheckEnv + "ADMIN_ROSTER_SHA256")
		require.NotEmpty(t, digest)
		require.False(t, bytes.Contains(out.Bytes(), []byte(digest)))
		require.Equal(t, 1, bytes.Count(out.Bytes(), []byte(`"admin_roster_match":`)))
		// A missing scope flag must never be interpreted as a negative finding.
		require.Equal(t, 1, bytes.Count(out.Bytes(), []byte(`"conversations_read":`)))
		var r exportCheckReport
		dec := json.NewDecoder(&out)
		dec.DisallowUnknownFields()
		require.NoError(t, dec.Decode(&r))
		require.Equal(t, io.EOF, dec.Decode(&struct{}{}))
		require.True(t, r.DiagnosticOnly && r.Disposed && r.SessionMatch && !r.Writes)
		require.Equal(t, "chat_export_readiness", r.Purpose)
		require.Equal(t, 3, r.Version)
		fields := []string{"rereply.chat-export-check.v3", runID.String(), endpoint.Hostname(), endpoint.Port(), f.database, f.owner, org.String(), role.String(), selected.String(), digest}
		expected, marshalErr := json.Marshal(fields)
		require.NoError(t, marshalErr)
		h := sha256.Sum256(expected)
		require.True(t, r.Binding == hex.EncodeToString(h[:]))
		require.Equal(t, state, r.Permission)
		require.Equal(t, next, r.Next)
		require.Equal(t, staff, r.StaffActive)
		require.Equal(t, other, r.Others)
		var n int64
		e := writer.QueryRow(parent, "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE datname=current_database() AND application_name=$1", database.SeedDiagnosticApplication).Scan(&n)
		planPGOK(t, e, "confirm observer session disposed")
		require.Zero(t, n)
		return r
	}
	refuse := func(ctx context.Context, args []string, key, value string) {
		t.Helper()
		lookup := func(k string) string {
			if k == key {
				return value
			}
			return get(k)
		}
		var stdout, stderr bytes.Buffer
		code := runExportCheck(ctx, args, lookup, &stdout, &stderr)
		require.Zero(t, stdout.Len())
		if len(args) > 0 {
			require.Equal(t, 2, code)
			require.True(t, stderr.String() == "chat-export-readiness:invalid-arguments\n")
		} else {
			require.Equal(t, 1, code)
			require.True(t, stderr.String() == "chat-export-readiness:unavailable\n")
		}
	}
	// Equal counts are insufficient. Bind the reviewed identities to the same
	// run as the role check and never expose the roster in the report.
	const rosterKey = exportCheckEnv + "ADMIN_ROSTER_SHA256"
	roster := func(run uuid.UUID, ids ...string) string {
		t.Helper()
		b, err := json.Marshal(append([]string{"rereply.chat-export-admins.v1", run.String()}, ids...))
		require.NoError(t, err)
		h := sha256.Sum256(b)
		return hex.EncodeToString(h[:])
	}
	refuse(parent, nil, "", "") // No roster supplied, never fall back to version 2.
	for _, bad := range []string{"", " ", "0", strings.Repeat("A", 64), strings.Repeat("x", 64), strings.Repeat("0", 65)} {
		refuse(parent, nil, rosterKey, bad)
	}
	approved := roster(runID, platform.String())
	values[rosterKey] = approved
	first := command("active", "review_role", true, 0)
	require.True(t, first.References == 1 && first.WorkspaceLinks == 1 && first.HomeRoles == 0 && first.Admins == 1 && first.Chat && !first.Contacts && first.Links == 0)
	require.False(t, first.Conversations)

	require.True(t, first.AdminRosterMatch)
	checkRoster := func(digest string, expected int64, match bool) {
		t.Helper()
		values[rosterKey] = digest
		next := "reconcile"
		if match {
			next = "review_role"
		}
		result := command("active", next, true, 0)
		require.Equal(t, expected, result.Admins)
		require.Equal(t, match, result.AdminRosterMatch)
		require.Equal(t, digest == approved, first.Binding == result.Binding)
	}
	checkRoster(approved, 1, true)
	checkRoster(roster(uuid.New(), platform.String()), 1, false)
	checkRoster(roster(runID, second.String()), 1, false)
	// A concurrent exchange cannot affect the second read in the old snapshot.
	session(pgx.RepeatableRead, func(ctx context.Context, tx pgx.Tx) {
		observe(ctx, tx, initial)
		setup("UPDATE public.users SET is_super_admin=(id=$1) WHERE id IN ($1,$2)", second, platform)
		ok, err := matchesExportAdmins(ctx, tx, exportCheckTarget{Run: runID, AdminRoster: approved}, 1)
		planPGOK(t, err, "review original roster")
		require.True(t, ok)
	})
	checkRoster(approved, 1, false)
	checkRoster(roster(runID, second.String()), 1, true)
	setup("UPDATE public.users SET is_super_admin=true WHERE id=$1", platform)
	admins := []string{platform.String(), second.String()}
	sort.Strings(admins)
	checkRoster(roster(runID, admins...), 2, true)
	checkRoster(roster(runID, admins[1], admins[0]), 2, false)
	setup("UPDATE public.users SET is_active=false WHERE id=$1", platform)
	checkRoster(roster(runID, second.String()), 1, true)
	setup("UPDATE public.users SET deleted_at=now() WHERE id=$1", second)
	checkRoster(roster(runID), 0, true)
	checkRoster(approved, 0, false)
	setup("UPDATE public.users SET is_super_admin=false,deleted_at=NULL WHERE id=$1", second)
	setup("UPDATE public.users SET is_active=true WHERE id=$1", platform)
	values[rosterKey] = approved
	require.Equal(t, first, command("active", "review_role", true, 0))

	// Reconcile Export with the seed diagnostic in the same snapshot.
	// A second writer can retire it between observations, but both
	// independent reads in the existing snapshot must still agree.
	const retire = "UPDATE public.permissions SET deleted_at=now() WHERE resource='chat' AND action='export'"
	const removeRetired = "DELETE FROM public.permissions WHERE resource='chat' AND action='export' AND deleted_at IS NOT NULL"
	session(pgx.RepeatableRead, func(ctx context.Context, tx pgx.Tx) {
		observe(ctx, tx, initial)
		setup(retire)
		observe(ctx, tx, initial)
	})
	retired := command("archived", "reconcile", true, 0)
	require.Zero(t, retired.Missing)
	require.Zero(t, retired.Conflicts)
	const insertExport = `INSERT INTO public.permissions(resource,action,description)
 VALUES('chat','export','Export chat conversations')`
	setup(insertExport)
	reject(pgx.RepeatableRead, org, selected)
	refuse(parent, nil, "", "") // One active and one archived row.
	setup(removeRetired)
	setup(insertExport)
	refuse(parent, nil, "", "") // Two active rows.
	setup(retire)
	refuse(parent, nil, "", "") // Two archived rows.
	setup(removeRetired)
	missing := command("missing", "review_missing_key", true, 0)
	require.Zero(t, missing.Missing)
	require.Zero(t, missing.Conflicts)
	setup(insertExport)
	require.Equal(t, first, command("active", "review_role", true, 0))

	// The same single-member role can reach native Inbox rows through
	// conversations:read even without contacts:read. Only its own links count.
	const linkInbox = `INSERT INTO public.role_permissions(custom_role_id,permission_id)
 SELECT $1::uuid,id FROM public.permissions WHERE resource='conversations' AND action='read'`
	const unlinkInbox = `DELETE FROM public.role_permissions rp USING public.permissions p
 WHERE rp.custom_role_id=$1 AND rp.permission_id=p.id AND p.resource='conversations' AND p.action='read'`
	setup(linkInbox, otherRole)
	session(pgx.RepeatableRead, func(ctx context.Context, tx pgx.Tx) {
		observe(ctx, tx, initial)
		setup(linkInbox, role)
		observe(ctx, tx, initial)
	})
	withInbox := initial
	withInbox.ConversationsRead = true
	expect(withInbox)
	review := command("active", "reconcile", true, 0)
	require.True(t, review.Conversations && !review.Contacts && review.Chat && review.References == 1 && review.Links == 0)
	setup(unlinkInbox, role)
	expect(initial)
	require.Equal(t, first, command("active", "review_role", true, 0))
	setup(unlinkInbox, otherRole)

	refuse(parent, []string{"do-not-echo"}, "", "")
	for k := range values {
		refuse(parent, nil, k, "")
	}
	for k, v := range map[string]string{
		"HOST": "different.invalid", "DATABASE": "another", "OWNER": "another", "PORT": "0",
		"STAFF": role.String(), "ROLE": otherRole.String(), "ORGANIZATION": otherOrg.String(),
		"RUN": uuid.Nil.String(),
	} {
		refuse(parent, nil, exportCheckEnv+k, v)
	}
	// Even matching URL and HOST values cannot authorize cleartext DNS
	// names. Exercise only the parser, without opening a connection.
	alias := *endpoint
	alias.Host = net.JoinHostPort("localhost", port)
	alias.RawQuery = "sslmode=disable"
	_, _, aliasAccepted := exportCheckInput(func(key string) string {
		switch key {
		case "WHATOMATE_DATABASE__URL":
			return alias.String()
		case exportCheckEnv + "HOST":
			return "localhost"
		default:
			return get(key)
		}
	})
	require.False(t, aliasAccepted)
	altered := *endpoint
	altered.RawQuery = "sslmode=disable&host=other.invalid"
	refuse(parent, nil, "WHATOMATE_DATABASE__URL", altered.String())
	altered.RawQuery = "sslmode=disable&sslmode=disable"
	refuse(parent, nil, "WHATOMATE_DATABASE__URL", altered.String())
	stopped, stop := context.WithCancel(parent)
	stop()
	refuse(stopped, nil, "", "")
	short, finish := context.WithTimeout(parent, time.Second)
	refuse(short, nil, "", "")
	finish()
	var incomplete bytes.Buffer
	require.Equal(t, 1, runExportCheck(parent, nil, get, exportShortWriter{}, &incomplete))
	require.True(t, incomplete.String() == "chat-export-readiness:unavailable\n")
	setup(link, role, "export")
	prior := command("active", "review_prior_link", true, 0)
	require.True(t, prior.Links == 1 && prior.Selected == 1)
	setup(unlink, role, "export")
	setup(link, otherRole, "export")
	external := command("active", "reconcile", true, 0)
	require.True(t, external.Links == 1 && external.Selected == 0)
	setup(unlink, otherRole, "export")
	setup("UPDATE public.custom_roles SET is_system=true WHERE id=$1", role)
	require.True(t, command("active", "reconcile", true, 0).System)
	setup("UPDATE public.custom_roles SET is_system=false,is_default=true WHERE id=$1", role)
	require.True(t, command("active", "reconcile", true, 0).Default)
	setup("UPDATE public.custom_roles SET is_default=false WHERE id=$1", role)
	setup(unlink, role, "read")
	require.False(t, command("active", "reconcile", true, 0).Chat)
	setup(link, role, "read")

	// The ordinary-workspace check must reject marker presence even when
	// its value is false. A concurrent change becomes visible on a fresh read.
	const mark = "UPDATE public.organizations SET settings=pg_catalog.jsonb_build_object($1::text,false) WHERE id=$2"
	for _, key := range []string{
		database.PlatformCompliancePurposeMarkerKey,
		database.PlatformComplianceInstagramMarkerKey,
		database.PlatformComplianceThreadsMarkerKey,
	} {
		session(pgx.RepeatableRead, func(ctx context.Context, tx pgx.Tx) {
			observe(ctx, tx, initial)
			setup(mark, key, org)
			observe(ctx, tx, initial)
		})
		reject(pgx.RepeatableRead, org, selected)
		refuse(parent, nil, "", "")
		setup("UPDATE public.organizations SET settings='{}'::jsonb WHERE id=$1", org)
		expect(initial)
	}

	reject(pgx.ReadCommitted, org, selected)
	reject(pgx.RepeatableRead, otherOrg, selected)
	reject(pgx.RepeatableRead, org, uuid.Nil)
	session(pgx.RepeatableRead, func(ctx context.Context, tx pgx.Tx) {
		observe(ctx, tx, initial)
		setup(assign, second, org, role)
		observe(ctx, tx, initial)
	})
	many := initial
	many.WorkspaceLinks, many.UniqueReferences, many.OtherActiveMembers = 2, 2, 1
	require.Equal(t, int64(2), command("active", "reconcile", true, 1).References)
	partner := uuid.New()
	setup("UPDATE public.user_organizations SET source='reseller', reseller_member_id=$1 WHERE organization_id=$2 AND user_id=$3", partner, org, second)
	command("active", "reconcile", true, 0)
	setup("INSERT INTO public.reseller_members(id,reseller_id,user_id,role,is_active) SELECT $1,id,$2,'owner',true FROM public.resellers", partner, second)
	command("active", "reconcile", true, 1)
	setup("UPDATE public.reseller_members SET is_active=false WHERE id=$1", partner)
	command("active", "reconcile", true, 0)
	setup("UPDATE public.user_organizations SET source='direct',reseller_member_id=NULL WHERE organization_id=$1 AND user_id=$2", org, second)
	expect(many)
	setup("UPDATE public.users SET organization_id=$1,role_id=$2 WHERE id=$3", org, role, second)
	many.HomeRoleUsers = 1
	expect(many)
	setup("UPDATE public.users SET is_active=false WHERE id=$1", second)
	many.OtherActiveMembers = 0
	require.Equal(t, int64(2), command("active", "reconcile", true, 0).References)
	expect(many)
	setup("UPDATE public.user_organizations SET deleted_at=now() WHERE user_id=$1", second)
	many.WorkspaceLinks = 1
	expect(many)
	setup("UPDATE public.users SET deleted_at=now() WHERE id=$1", second)
	expect(initial)

	setup("UPDATE public.users SET is_super_admin=true WHERE id=$1", selected)
	elevated := initial
	elevated.ExpectedActiveMember = false
	elevated.ActivePlatformAdmins = 2
	expect(elevated)
	require.Equal(t, int64(2), command("active", "reconcile", false, 0).Admins)
	setup("UPDATE public.users SET is_super_admin=false,is_active=false WHERE id=$1", selected)
	unavailable := initial
	unavailable.ExpectedActiveMember = false
	expect(unavailable)
	command("active", "reconcile", false, 0)
	setup("UPDATE public.users SET is_active=true WHERE id=$1", selected)
	member := uuid.New()
	setup("UPDATE public.user_organizations SET source='reseller',reseller_member_id=$1 WHERE organization_id=$2 AND user_id=$3", member, org, selected)
	expect(unavailable)
	setup(`INSERT INTO public.reseller_members(id,reseller_id,user_id,role,is_active)
              SELECT $1,id,$2,'admin',true FROM public.resellers`, member, selected)
	expect(initial)
	setup("UPDATE public.reseller_members SET is_active=false WHERE id=$1", member)
	expect(unavailable)
	setup("UPDATE public.user_organizations SET source='direct',reseller_member_id=NULL WHERE organization_id=$1 AND user_id=$2", org, selected)
	expect(initial)

	// A role could include all contacts, or grants could already exist in
	// another workspace. Surface the facts without treating them as approval.
	setup(`INSERT INTO public.role_permissions(custom_role_id,permission_id)
            SELECT $1::uuid,id FROM public.permissions WHERE resource='contacts' AND action='read'`, role)
	broad := initial
	broad.ContactsRead = true
	require.True(t, command("active", "reconcile", true, 0).Contacts)
	expect(broad)
	setup(link, otherRole, "export")
	broad.Catalog.AllRoleLinks = 1
	expect(broad)
	setup(link, role, "export")
	broad.Catalog.AllRoleLinks, broad.Catalog.SelectedRoleLinks = 2, 1
	expect(broad)
	setup(unlink, role, "export")
	setup(unlink, otherRole, "export")
	setup("UPDATE public.permissions SET deleted_at=now() WHERE resource='chat' AND action='export'")
	broad.Catalog = ChatExportReadiness{ChatRead: true, ArchivedRows: 1}
	expect(broad)
	command("archived", "reconcile", true, 0)
	setup("DELETE FROM public.permissions WHERE resource='chat' AND action='export'")
	broad.Catalog.ArchivedRows = 0
	command("missing", "reconcile", true, 0)
	expect(broad)
	setup(assign, selected, org, role)
	reject(pgx.RepeatableRead, org, selected)
	refuse(parent, nil, "", "")
	setup("DELETE FROM public.user_organizations WHERE user_id=$1 AND organization_id=$2", selected, org)
	setup(assign, selected, org, role)
	setup(assign, second, otherOrg, role)
	reject(pgx.RepeatableRead, org, selected)
	refuse(parent, nil, "", "")
	setup("DELETE FROM public.user_organizations WHERE user_id=$1", second)
	expect(broad)
	setup("ALTER TABLE public.user_organizations ENABLE ROW LEVEL SECURITY")
	reject(pgx.RepeatableRead, org, selected)
	refuse(parent, nil, "", "")
	setup("ALTER TABLE public.user_organizations DISABLE ROW LEVEL SECURITY")
	expect(broad)
	setup("DELETE FROM public.role_permissions rp USING public.permissions p WHERE rp.permission_id=p.id AND rp.custom_role_id=$1 AND p.resource='contacts' AND p.action='read'", role)
	command("missing", "review_missing_key", true, 0)
	// Other missing and retired keys count separately from Export.
	setup(`DELETE FROM public.permissions WHERE resource='users' AND action='read';
UPDATE public.permissions SET deleted_at=now() WHERE resource='users' AND action='write'`)
	checkSeed := func(state, next string) {
		t.Helper()
		before := seedDiagnosticFixtureRows(t, f)
		report := command(state, next, true, 0)
		require.Equal(t, 2, report.Missing)
		require.Equal(t, 1, report.Conflicts)
		require.Equal(t, before, seedDiagnosticFixtureRows(t, f))
	}
	checkSeed("missing", "review_missing_key")
	setup(insertExport)
	checkSeed("active", "review_role")
	setup(retire)
	checkSeed("archived", "reconcile")
	setup(removeRetired)
	setup("CREATE TABLE public.rereply_schema_state(id integer)")
	reject(pgx.RepeatableRead, org, selected)
	refuse(parent, nil, "", "")
}
