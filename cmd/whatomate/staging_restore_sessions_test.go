package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strings"
	"testing"

	"github.com/jackc/pgx/v5"
	"github.com/stretchr/testify/require"
)

type restoreFixtureRow struct{ values []any }

func (r restoreFixtureRow) Scan(dest ...any) error {
	if len(dest) != len(r.values) {
		return errors.New("fixture shape")
	}
	for i, v := range r.values {
		switch p := dest[i].(type) {
		case *string:
			*p = v.(string)
		case *int:
			*p = v.(int)
		case *bool:
			*p = v.(bool)
		}
	}
	return nil
}

type restoreFixtureQuery struct {
	role  string
	query *string
}

func (f restoreFixtureQuery) QueryRow(ctx context.Context, sql string, args ...any) pgx.Row {
	*f.query = sql
	return restoreFixtureRow{[]any{f.role, f.role, "rereply", 17, true}}
}

func TestStagingRestoreSessionUsesOnlyDeployedComponentSlots(t *testing.T) {
	for _, component := range []string{"omnitech-web", "rereply-rls-migrate"} {
		t.Run(component, func(t *testing.T) {
			target := fmt.Sprintf("%x", sha256.Sum256([]byte("restored.invalid:25060")))
			env := map[string]string{"WHATOMATE_APP__ENVIRONMENT": "staging", "WHATOMATE_DATABASE__RUNTIME_ROLE": "rereply_app",
				"WHATOMATE_DATABASE__URL":           "postgresql://rereply_app:synthetic@restored.invalid:25060/rereply?sslmode=require",
				"WHATOMATE_DATABASE__MIGRATION_URL": "postgresql://doadmin:synthetic@restored.invalid:25060/rereply?sslmode=require"}
			var read, users []string
			disposed := 0
			var query string
			open := func(ctx context.Context, d planDeadline, c *pgx.ConnConfig) (restoreSessionQuery, func() bool, error) {
				require.Equal(t, "on", c.RuntimeParams["default_transaction_read_only"])
				require.Equal(t, "pg_catalog", c.RuntimeParams["search_path"])
				users = append(users, c.User)
				return restoreFixtureQuery{c.User, &query}, func() bool { disposed++; return true }, nil
			}
			var out, errOut bytes.Buffer
			args := []string{"-component", component, "-restored-endpoint-sha256", target, "-protected-preflight-sha256", strings.Repeat("a", 64)}
			rc := runStagingRestoreSessions(context.Background(), args, func(k string) string { read = append(read, k); return env[k] }, open, &out, &errOut)
			require.Zero(t, rc, errOut.String())
			require.Contains(t, query, "current_user")
			require.Contains(t, query, "session_user")
			require.Contains(t, query, "pg_catalog.current_database()")
			require.Contains(t, query, "transaction_read_only")
			require.NotContains(t, out.String(), "synthetic")
			require.NotContains(t, out.String(), "restored.invalid")
			require.NotContains(t, out.String(), "postgresql")
			var observed struct {
				Component string            `json:"component"`
				Slots     map[string]string `json:"verified_current_and_session_users"`
				Pin       string            `json:"restored_private_endpoint_sha256"`
				Review    string            `json:"protected_preflight_sha256"`
			}
			require.NoError(t, json.Unmarshal(out.Bytes(), &observed))
			require.Equal(t, component, observed.Component)
			require.Equal(t, target, observed.Pin)
			require.Equal(t, strings.Repeat("a", 64), observed.Review)
			require.Len(t, observed.Slots, len(users))
			require.Equal(t, "rereply_app", observed.Slots["WHATOMATE_DATABASE__URL"])
			if component == "omnitech-web" {
				require.Equal(t, []string{"rereply_app"}, users)
				require.NotContains(t, read, "WHATOMATE_DATABASE__MIGRATION_URL")
			} else {
				require.Equal(t, []string{"rereply_app", "doadmin"}, users)
				require.Equal(t, "doadmin", observed.Slots["WHATOMATE_DATABASE__MIGRATION_URL"])
			}
			require.Equal(t, len(users), disposed)
		})
	}
}

func TestStagingRestoreSessionRefusesWrongBindingsAndPartialResults(t *testing.T) {
	base := map[string]string{"WHATOMATE_APP__ENVIRONMENT": "staging", "WHATOMATE_DATABASE__RUNTIME_ROLE": "rereply_app",
		"WHATOMATE_DATABASE__URL":           "postgresql://rereply_app:synthetic@restored.invalid:25060/rereply?sslmode=require",
		"WHATOMATE_DATABASE__MIGRATION_URL": "postgresql://doadmin:synthetic@restored.invalid:25060/rereply?sslmode=require"}
	pin := fmt.Sprintf("%x", sha256.Sum256([]byte("restored.invalid:25060")))
	for _, scenario := range []string{"production", "source-endpoint", "wrong-owner", "runtime-equals-owner", "unsafe-url", "non-tls", "missing-owner", "connect-error", "row-error", "wrong-current", "wrong-session", "wrong-db", "wrong-major", "writable", "cleanup"} {
		t.Run(scenario, func(t *testing.T) {
			input := map[string]string{}
			for k, v := range base {
				input[k] = v
			}
			const own = "WHATOMATE_DATABASE__MIGRATION_URL"
			switch scenario {
			case "production":
				input["WHATOMATE_APP__ENVIRONMENT"] = "production"
			case "source-endpoint":
				input[own] = strings.Replace(input[own], "restored.invalid", "original.invalid", 1)
			case "wrong-owner":
				input[own] = strings.Replace(input[own], "doadmin", "other", 1)
			case "runtime-equals-owner":
				input["WHATOMATE_DATABASE__URL"] = input[own]
			case "unsafe-url":
				input[own] += "&host=elsewhere.invalid"
			case "non-tls":
				input[own] = strings.Replace(input[own], "require", "disable", 1)
			case "missing-owner":
				delete(input, own)
			}
			var out, errOut bytes.Buffer
			opened, disposed := 0, 0
			open := func(_ context.Context, _ planDeadline, c *pgx.ConnConfig) (restoreSessionQuery, func() bool, error) {
				opened++
				close := func() bool { disposed++; return scenario != "cleanup" || c.User != "doadmin" }
				if c.User == "doadmin" && scenario == "connect-error" {
					return nil, close, errors.New("sensitive driver text")
				}
				values := []any{c.User, c.User, "rereply", 17, true}
				if c.User == "doadmin" {
					switch scenario {
					case "row-error":
						values = nil
					case "wrong-current":
						values[0] = "another role"
					case "wrong-session":
						values[1] = "another role"
					case "wrong-db":
						values[2] = "other"
					case "wrong-major":
						values[3] = 16
					case "writable":
						values[4] = false
					}
				}
				return restoreFixtureResult{values}, close, nil
			}
			rc := runStagingRestoreSessions(context.Background(), []string{"-component", "rereply-rls-migrate", "-restored-endpoint-sha256", pin, "-protected-preflight-sha256", strings.Repeat("a", 64)}, func(k string) string { return input[k] }, open, &out, &errOut)
			require.NotZero(t, rc)
			require.Empty(t, out.String())
			require.NotContains(t, errOut.String(), "sensitive")
			require.Equal(t, opened, disposed)
			if scenario == "production" || scenario == "source-endpoint" || scenario == "wrong-owner" || scenario == "runtime-equals-owner" || scenario == "unsafe-url" || scenario == "non-tls" || scenario == "missing-owner" {
				require.Zero(t, opened)
			}
		})
	}
}

type restoreFixtureResult struct{ values []any }

func (f restoreFixtureResult) QueryRow(_ context.Context, _ string, _ ...any) pgx.Row {
	return restoreFixtureRow{f.values}
}

func TestStagingRestoreSessionEndpointMatchesOwnerPlanNormalization(t *testing.T) {
	for _, tc := range []struct{ host, endpoint string }{
		{"Private.Staging.Example.", "private.staging.example:25060"}, {"192.0.2.8", "192.0.2.8:25060"},
		{"2001:0db8:0:0:0:0:0:1", "[2001:db8::1]:25060"}, {"::ffff:192.0.2.1", "[::ffff:c000:201]:25060"},
	} {
		require.Equal(t, fmt.Sprintf("%x", sha256.Sum256([]byte(tc.endpoint))), restoreEndpointDigest(tc.host, 25060))
	}
}

func TestStagingRestoreComponentProvesItsOwnSessionsBeforeNormalDispatch(t *testing.T) {
	endpoint := fmt.Sprintf("%x", sha256.Sum256([]byte("restored.invalid:25060")))
	pin := strings.Repeat("a", 64)
	fields := []string{"-restored-endpoint-sha256", endpoint, "-protected-preflight-sha256", pin}
	for _, tc := range []struct {
		command, component, normal string
		roles                      []string
	}{
		{"staging-restore-web", "omnitech-web", "server", []string{"rereply_app"}},
		{"staging-restore-pre-deploy", "rereply-rls-migrate", "rls-migrate", []string{"rereply_app", "doadmin"}},
	} {
		t.Run(tc.command, func(t *testing.T) {
			for _, scenario := range []string{"pass", "wrong-role", "cleanup-refused", "wrong-endpoint", "missing-preflight", "extra-command", "repeated-flag", "output-error"} {
				t.Run(scenario, func(t *testing.T) {
					env := map[string]string{"WHATOMATE_APP__ENVIRONMENT": "staging", "WHATOMATE_DATABASE__RUNTIME_ROLE": "rereply_app",
						"WHATOMATE_DATABASE__URL":           "postgresql://rereply_app:synthetic@restored.invalid:25060/rereply?sslmode=require",
						"WHATOMATE_DATABASE__MIGRATION_URL": "postgresql://doadmin:synthetic@restored.invalid:25060/rereply?sslmode=require"}
					args := append([]string{tc.command}, fields...)
					switch scenario {
					case "wrong-endpoint":
						args[2] = strings.Repeat("d", 64)
					case "missing-preflight":
						args = args[:3]
					case "extra-command":
						args = append(args, "-rollback")
					case "repeated-flag":
						args = append(args, "-restored-endpoint-sha256", endpoint)
					}
					var stdout, stderr bytes.Buffer
					var output io.Writer = &stdout
					if scenario == "output-error" {
						output = restoreOutputFailure{}
					}
					var opened, closed, dispatched []string
					open := func(_ context.Context, _ planDeadline, c *pgx.ConnConfig) (restoreSessionQuery, func() bool, error) {
						role := c.User
						opened = append(opened, role)
						actual := role
						if scenario == "wrong-role" && role == tc.roles[len(tc.roles)-1] {
							actual = "different"
						}
						return restoreFixtureResult{[]any{actual, role, "rereply", 17, true}}, func() bool {
							closed = append(closed, role)
							return scenario != "cleanup-refused" || role != tc.roles[len(tc.roles)-1]
						}, nil
					}
					dispatch := func(cmd string) func([]string) {
						return func(flags []string) {
							require.Equal(t, tc.roles, closed)
							require.Equal(t, []string{"-config", "config.toml"}, flags)
							require.True(t, strings.HasSuffix(stdout.String(), "\n"))
							dispatched = append(dispatched, cmd)
						}
					}
					get := func(key string) string {
						if tc.component == "omnitech-web" {
							require.NotEqual(t, "WHATOMATE_DATABASE__MIGRATION_URL", key)
						}
						return env[key]
					}
					rc := runStagingRestoreComponent(context.Background(), args, get, open, output, &stderr, dispatch("server"), dispatch("rls-migrate"))
					require.Equal(t, opened, closed)
					if scenario != "pass" {
						require.NotZero(t, rc)
						require.Empty(t, stdout.String())
						require.Empty(t, dispatched)
						require.Equal(t, "staging restore sessions refused\n", stderr.String())
						return
					}
					require.Zero(t, rc)
					require.Equal(t, tc.roles, opened)
					require.Equal(t, []string{tc.normal}, dispatched)
					require.Empty(t, stderr.String())
					body := strings.TrimPrefix(stdout.String(), "REREPLY_STAGING_RESTORE_SESSION_V1 ")
					require.NotEqual(t, stdout.String(), body)
					require.Equal(t, 1, strings.Count(body, "\n"))
					// Byte-for-byte equivalence to the real standalone probe, including its newline.
					var bare bytes.Buffer
					rc = runStagingRestoreSessions(context.Background(), append([]string{"-component", tc.component}, fields...), get, open, &bare, &stderr)
					require.Zero(t, rc)
					require.Equal(t, bare.String(), body)
				})
			}
		})
	}
}

type restoreOutputFailure struct{}

func (restoreOutputFailure) Write([]byte) (int, error) { return 0, errors.New("write failed") }
