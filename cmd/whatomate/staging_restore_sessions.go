package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/netip"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

const restoreSessionSQL = `SELECT current_user::text,session_user::text,pg_catalog.current_database()::text,
	pg_catalog.current_setting('server_version_num')::int/10000,
	pg_catalog.current_setting('transaction_read_only')='on'`

type restoreSessionQuery interface {
	QueryRow(context.Context, string, ...any) pgx.Row
}

type restoreSessionOpen func(context.Context, planDeadline, *pgx.ConnConfig) (restoreSessionQuery, func() bool, error)

func openRestoreSession(ctx context.Context, d planDeadline, c *pgx.ConnConfig) (restoreSessionQuery, func() bool, error) {
	conn, tx, err := openPlanSession(ctx, c)
	return tx, func() bool { return disposePlanSession(d, conn, tx, false).complete() }, err
}

type restoreSlot struct{ key, role string }

var errRestoreSession = errors.New("staging restore session unavailable")

func restoreSessionHash(value string) bool {
	if len(value) != 64 || strings.ToLower(value) != value {
		return false
	}
	_, err := hex.DecodeString(value)
	return err == nil
}

func restoreEndpointDigest(host string, port uint16) string {
	host = strings.ToLower(strings.TrimSuffix(host, "."))
	if ip, err := netip.ParseAddr(host); err == nil {
		host = ip.String()
		if ip.Is4In6() {
			// Python ipaddress, used by the owner plan, renders these as IPv6 hex.
			b := ip.As16()
			host = fmt.Sprintf("::ffff:%x:%x", binary.BigEndian.Uint16(b[12:14]), binary.BigEndian.Uint16(b[14:]))
		}
	}
	endpoint := net.JoinHostPort(host, strconv.Itoa(int(port)))
	return fmt.Sprintf("%x", sha256.Sum256([]byte(endpoint)))
}

func restoreSlotConfig(dsn string, slot restoreSlot, pin string, d planDeadline, ctx context.Context) (*pgx.ConnConfig, error) {
	// Provisioning uses explicit role-specific PostgreSQL URLs on the private TLS
	// endpoint. Do not follow conninfo, service, host or authentication overrides.
	u, err := url.Parse(dsn)
	if err != nil || (u.Scheme != "postgresql" && u.Scheme != "postgres") || u.User == nil ||
		u.User.Username() != slot.role || u.Hostname() == "" || u.Port() == "" || u.EscapedPath() != "/rereply" || u.Fragment != "" {
		return nil, errRestoreSession
	}
	opts, err := url.ParseQuery(u.RawQuery)
	if err != nil || len(opts) != 1 || len(opts["sslmode"]) != 1 {
		return nil, errRestoreSession
	}
	switch opts.Get("sslmode") {
	case "require", "verify-ca", "verify-full":
	default:
		return nil, errRestoreSession
	}
	password, ok := u.User.Password()
	port, err := strconv.ParseUint(u.Port(), 10, 16)
	if !ok || password == "" || err != nil || port == 0 || restoreEndpointDigest(u.Hostname(), uint16(port)) != pin {
		return nil, errRestoreSession
	}
	c, err := parseMigrationPlanConfig(dsn)
	if err != nil || c.TLSConfig == nil || c.Database != "rereply" || c.User != slot.role || c.RuntimeParams["role"] != "" ||
		restoreEndpointDigest(c.Host, c.Port) != pin {
		return nil, errRestoreSession
	}
	for _, fallback := range c.Fallbacks {
		if fallback == nil || fallback.TLSConfig == nil || restoreEndpointDigest(fallback.Host, fallback.Port) != pin {
			return nil, errRestoreSession
		}
	}
	name := planRuntimeName
	if slot.role == "doadmin" {
		name = planOwnerName
	}
	c, err = planObserverConfig(c, name, d, ctx)
	if err != nil {
		return nil, errRestoreSession
	}
	c.RuntimeParams["application_name"] = "rereply-stage-restore-session"
	return c, nil
}

func verifyRestoreSession(ctx context.Context, d planDeadline, c *pgx.ConnConfig, role string, open restoreSessionOpen) (ok bool) {
	session, closeSession, err := open(ctx, d, c)
	if closeSession == nil {
		return false
	}
	defer func() {
		if !closeSession() {
			ok = false
		}
	}()
	if err != nil || session == nil {
		return false
	}
	var current, login, db string
	var major int
	var readOnly bool
	err = session.QueryRow(ctx, restoreSessionSQL).Scan(&current, &login, &db, &major, &readOnly)
	return err == nil && current == role && login == role && db == "rereply" && major == 17 && readOnly && d.alive(ctx)
}

// This command runs only when explicitly invoked inside a staging component.
// Its argv contains public fingerprints. The protected collector must separately
// establish the actual deployment and component from which stdout was collected.
func runStagingRestoreSessions(parent context.Context, args []string, getenv func(string) string, open restoreSessionOpen, stdout, stderr io.Writer) int {
	refuse := func() int {
		_, _ = fmt.Fprintln(stderr, "staging restore sessions refused")
		return 1
	}
	flags := flag.NewFlagSet("staging-restore-sessions", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	component := flags.String("component", "", "deployed staging component")
	pin := flags.String("restored-endpoint-sha256", "", "reviewed restored private endpoint fingerprint")
	preflight := flags.String("protected-preflight-sha256", "", "protected preflight fingerprint")
	if flags.Parse(args) != nil || flags.NArg() != 0 || !restoreSessionHash(*pin) || !restoreSessionHash(*preflight) ||
		getenv("WHATOMATE_APP__ENVIRONMENT") != "staging" || getenv("WHATOMATE_DATABASE__RUNTIME_ROLE") != "rereply_app" {
		return refuse()
	}
	slots := []restoreSlot{{"WHATOMATE_DATABASE__URL", "rereply_app"}}
	switch *component {
	case "omnitech-web":
	case "rereply-rls-migrate":
		slots = append(slots, restoreSlot{"WHATOMATE_DATABASE__MIGRATION_URL", "doadmin"})
	default:
		return refuse()
	}
	d, ok := newPlanDeadline(parent, time.Now())
	if !ok {
		return refuse()
	}
	ctx, cancel := context.WithDeadline(parent, d.workAt)
	defer cancel()
	configs := make([]*pgx.ConnConfig, 0, len(slots))
	for _, s := range slots {
		c, err := restoreSlotConfig(getenv(s.key), s, *pin, d, ctx)
		if err != nil {
			return refuse()
		}
		configs = append(configs, c)
	}
	verified := map[string]string{}
	for i, s := range slots {
		if !verifyRestoreSession(ctx, d, configs[i], s.role, open) {
			return refuse()
		}
		verified[s.key] = s.role
	}
	if parent.Err() != nil || !time.Now().Before(d.finalAt) {
		return refuse()
	}
	report := struct {
		Schema    int               `json:"schema_version"`
		Component string            `json:"component"`
		Preflight string            `json:"protected_preflight_sha256"`
		Endpoint  string            `json:"restored_private_endpoint_sha256"`
		Database  string            `json:"database"`
		PGMajor   int               `json:"postgres_major"`
		Slots     map[string]string `json:"verified_current_and_session_users"`
	}{Schema: 1, Component: *component, Preflight: *preflight, Endpoint: *pin, Database: "rereply", PGMajor: 17, Slots: verified}
	if json.NewEncoder(stdout).Encode(report) != nil {
		return refuse()
	}
	return 0
}

// Only these two staging component commands may frame a probe result and then
// enter the corresponding ordinary product path. Image and deployment identity
// are observed outside the process by the protected collector.
func runStagingRestoreComponent(ctx context.Context, args []string, getenv func(string) string, open restoreSessionOpen,
	stdout, stderr io.Writer, server, migrate func([]string)) int {
	refuse := func() int {
		_, _ = fmt.Fprintln(stderr, "staging restore sessions refused")
		return 1
	}
	if len(args) != 5 || args[1] != "-restored-endpoint-sha256" || args[3] != "-protected-preflight-sha256" {
		return refuse()
	}
	var component string
	var dispatch func([]string)
	switch args[0] {
	case "staging-restore-web":
		component, dispatch = "omnitech-web", server
	case "staging-restore-pre-deploy":
		component, dispatch = "rereply-rls-migrate", migrate
	default:
		return refuse()
	}
	var report bytes.Buffer
	probeArgs := append([]string{"-component", component}, args[1:]...)
	if rc := runStagingRestoreSessions(ctx, probeArgs, getenv, open, &report, stderr); rc != 0 {
		return rc
	}
	const marker = "REREPLY_STAGING_RESTORE_SESSION_V1 "
	line := marker + report.String()
	n, err := io.WriteString(stdout, line)
	if err != nil || n != len(line) {
		return refuse()
	}
	dispatch([]string{"-config", "config.toml"})
	return 0
}
