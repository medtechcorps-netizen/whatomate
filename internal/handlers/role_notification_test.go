package handlers

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/redis/go-redis/v9"
	"github.com/shridarpatil/whatomate/internal/config"
	"github.com/shridarpatil/whatomate/internal/queue"
	ws "github.com/shridarpatil/whatomate/internal/websocket"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"github.com/valyala/fasthttp"
	"github.com/zerodha/fastglue"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
)

// Exercise the registered role PUT, GORM writes, commit callback and real hubs.
// The database connection and Redis command transport are synthetic.
type roleGrantFixture struct {
	t                                               *testing.T
	workspace, home, actor, staff, role, permission uuid.UUID
	failCommit, commitOK, assigned                  bool
	evicted                                         []string
	published                                       []queue.RealtimeEvent
	refusal                                         string
	systemRole, catalogRead, mutation              bool
}

func (f *roleGrantFixture) Driver() driver.Driver                        { return f }
func (f *roleGrantFixture) Open(string) (driver.Conn, error)             { return f, nil }
func (f *roleGrantFixture) Connect(context.Context) (driver.Conn, error) { return f, nil }
func (f *roleGrantFixture) Close() error                                 { return nil }
func (f *roleGrantFixture) Begin() (driver.Tx, error)                    { return f, nil }
func (f *roleGrantFixture) Rollback() error                              { return nil }
func (f *roleGrantFixture) Prepare(string) (driver.Stmt, error) {
	return nil, errors.New("unexpected prepare")
}
func (f *roleGrantFixture) Commit() error {
	if f.failCommit {
		return errors.New("synthetic commit failure")
	}
	f.commitOK = true
	return nil
}

func (f *roleGrantFixture) QueryContext(_ context.Context, q string, args []driver.NamedValue) (driver.Rows, error) {
	q = strings.ToLower(strings.Join(strings.Fields(strings.ReplaceAll(q, `"`, "")), " "))
	if f.refusal != "" && (strings.HasPrefix(q, "insert ") || strings.HasPrefix(q, "update ") || strings.HasPrefix(q, "delete ")) {
		f.mutation = true
		return nil, errors.New("role refusal must not persist changes")
	}
	row := func(columns string, values ...driver.Value) (driver.Rows, error) {
		return &incomingAccountRows{strings.Fields(columns), values}, nil
	}
	switch {
	case strings.Contains(q, "true as exists") && strings.Contains(q, "from public.organizations"):
		assert.Equal(f.t, f.workspace.String(), args[len(args)-1].Value)
		return row("exists compliance invalid", true, false, false)
	case strings.Contains(q, "from users") && strings.Contains(q, "is_active ="):
		assert.Equal(f.t, f.actor.String(), args[0].Value)
		return row("id is_super_admin", f.actor.String(), f.refusal == "")
	case f.refusal != "" && strings.Contains(q, "from user_organizations"):
		assert.Equal(f.t, f.actor.String(), args[0].Value)
		assert.Equal(f.t, f.workspace.String(), args[1].Value)
		return row("user_id organization_id source", f.actor.String(), f.workspace.String(), "direct")
	case strings.Contains(q, "from custom_roles"):
		if f.refusal != "" && strings.Contains(q, "name =") {
			return row("id") // no duplicate target name
		}
		assert.Equal(f.t, f.role.String(), args[0].Value)
		assert.Equal(f.t, f.workspace.String(), args[1].Value)
		return row("id organization_id name is_system", f.role.String(), f.workspace.String(), "Staff", f.systemRole)
	case strings.Contains(q, "join role_permissions"):
		if f.refusal != "" {
			return row("custom_role_id id resource action", f.role.String(), f.permission.String(), "chat", "read")
		}
		return row("custom_role_id id resource action")
	case strings.Contains(q, "from permissions"):
		f.catalogRead = true
		assert.Contains(f.t, q, "deleted_at is null")
		assert.Contains(f.t, q, "for share")
		switch f.refusal {
		case "missing":
			return row("id resource action")
		case "partial":
			return row("id resource action", f.permission.String(), "chat", "read")
		case "retired":
			return row("id resource action deleted_at", uuid.NewString(), "chat", "export", time.Unix(1, 0).UTC())
		case "mismatch":
			return row("id resource action", uuid.NewString(), "contacts", "export")
		case "lookup":
			return nil, errors.New("catalog unavailable")
		}
		assert.Equal(f.t, "chat", args[0].Value)
		assert.Equal(f.t, "export", args[1].Value)
		return row("id resource action", f.permission.String(), "chat", "export")
	case strings.HasPrefix(q, "insert into permissions"):
		return row("id", f.permission.String())
	case strings.HasPrefix(q, "insert into role_permissions"):
		columns := "custom_role_id permission_id"
		first, second := f.role, f.permission
		if strings.Contains(q, "(permission_id,custom_role_id)") {
			columns = "permission_id custom_role_id"
			first, second = f.permission, f.role
		}
		if args[0].Value != first.String() || args[1].Value != second.String() {
			return nil, errors.New("association selected another role or permission")
		}
		f.assigned = true
		return row(columns, first.String(), second.String())
	case strings.Contains(q, " union ") && strings.Contains(q, "from user_organizations"):
		assert.Equal(f.t, []any{f.workspace.String(), f.role.String(), f.workspace.String(), f.role.String()},
			[]any{args[0].Value, args[1].Value, args[2].Value, args[3].Value})
		assert.Equal(f.t, 3, strings.Count(q, "deleted_at is null"))
		return row("id notify", f.staff.String(), true)
	case strings.HasPrefix(q, "select id from users") && strings.Contains(q, "role_id ="):
		return row("id") // Staff's home role is in another workspace.
	case strings.HasPrefix(q, "select user_id from user_organizations"):
		return row("user_id", f.staff.String())
	case strings.HasPrefix(q, "select organization_id from users"):
		return row("organization_id", f.home.String())
	case strings.Contains(q, "full_name") && strings.Contains(q, "from users"):
		return row("full_name", "Operator")
	case strings.HasPrefix(q, "insert into audit_logs"):
		return row("id", uuid.NewString())
	case strings.HasPrefix(q, "select count(*) from users"):
		return row("count", int64(0))
	default:
		f.t.Errorf("unexpected synthetic query: %s", q)
		return nil, errors.New("unexpected query")
	}
}

func (f *roleGrantFixture) ExecContext(_ context.Context, q string, args []driver.NamedValue) (driver.Result, error) {
	q = strings.ToLower(strings.ReplaceAll(q, `"`, ""))
	if f.refusal != "" && !strings.Contains(q, "pg_catalog.set_config") {
		f.mutation = true
		return nil, errors.New("role refusal must not persist changes")
	}
	switch {
	case strings.Contains(q, "pg_catalog.set_config"):
		assert.Equal(f.t, f.workspace.String(), args[1].Value)
	case strings.HasPrefix(q, "delete from role_permissions"), strings.HasPrefix(q, "update custom_roles"), strings.HasPrefix(q, "insert into audit_logs"):
	default:
		f.t.Errorf("unexpected synthetic write: %s", q)
		return nil, errors.New("unexpected write")
	}
	return driver.RowsAffected(1), nil
}

func (f *roleGrantFixture) DialHook(n redis.DialHook) redis.DialHook { return n }
func (f *roleGrantFixture) ProcessPipelineHook(n redis.ProcessPipelineHook) redis.ProcessPipelineHook {
	return n
}
func (f *roleGrantFixture) ProcessHook(_ redis.ProcessHook) redis.ProcessHook {
	return func(_ context.Context, cmd redis.Cmder) error {
		switch c := cmd.(type) {
		case *redis.StringCmd:
			assert.Equal(f.t, userPermissionsCachePrefix+f.actor.String()+":"+f.workspace.String(), c.Args()[1])
			c.SetVal(`{"permissions":["roles:write"]}`)
		case *redis.ScanCmd:
			assert.Equal(f.t, userPermissionsCachePrefix+f.staff.String()+":*", c.Args()[3])
			c.SetVal([]string{userPermissionsCachePrefix + f.staff.String() + ":" + f.workspace.String()}, 0)
		case *redis.IntCmd:
			switch c.Name() {
			case "del":
				f.evicted = append(f.evicted, c.Args()[1].(string))
				assert.True(f.t, f.commitOK, "cache eviction before tenant commit")
			case "publish":
				assert.True(f.t, f.commitOK, "notification before tenant commit")
				assert.Equal(f.t, queue.RealtimeUserChannel, c.Args()[1])
				var event queue.RealtimeEvent
				assert.NoError(f.t, json.Unmarshal(c.Args()[2].([]byte), &event))
				f.published = append(f.published, event)
			default:
				f.t.Errorf("unexpected Redis command %s", c.Name())
			}
		default:
			f.t.Errorf("unexpected Redis command %s", cmd.Name())
		}
		return nil
	}
}

func TestRoleGrantNotifiesSelectedWorkspaceAfterCommit(t *testing.T) {
	for _, fail := range []bool{false, true} {
		t.Run(fmt.Sprintf("commit_fails_%t", fail), func(t *testing.T) {
			f := &roleGrantFixture{t: t, workspace: uuid.New(), home: uuid.New(), actor: uuid.New(), staff: uuid.New(), role: uuid.New(), permission: uuid.New(), failCommit: fail}
			pool := sql.OpenDB(f)
			t.Cleanup(func() { _ = pool.Close() })
			pool.SetMaxOpenConns(1)
			db, err := gorm.Open(postgres.New(postgres.Config{Conn: pool}), &gorm.Config{DisableAutomaticPing: true})
			require.NoError(t, err)
			cache := redis.NewClient(&redis.Options{Addr: "unused.invalid:6379", MaxRetries: -1})
			t.Cleanup(func() { _ = cache.Close() })
			cache.AddHook(f)
			local := &App{DB: db, Redis: cache, Log: testutil.NopLogger(), WSHub: ws.NewHub(testutil.NopLogger()), Config: &config.Config{Database: config.DatabaseConfig{RLSEnabled: true}}}
			peer := &App{Log: testutil.NopLogger(), WSHub: ws.NewHub(testutil.NopLogger())}
			type tab struct {
				hub       *ws.Hub
				user, org uuid.UUID
				client    *ws.Client
			}
			var tabs []tab
			for _, replica := range []*App{local, peer} {
				go replica.WSHub.Run()
				for _, address := range [][2]uuid.UUID{{f.staff, f.workspace}, {f.staff, f.home}, {f.actor, f.workspace}} {
					client := ws.NewClient(replica.WSHub, nil, address[0], address[1])
					replica.WSHub.Register(client)
					tabs = append(tabs, tab{replica.WSHub, address[0], address[1], client})
					t.Cleanup(func() { replica.WSHub.Unregister(client) })
				}
				require.Eventually(t, func() bool { return replica.WSHub.GetClientCount() == 3 }, time.Second, time.Millisecond)
			}
			router := fastglue.NewGlue()
			router.Before(func(r *fastglue.Request) *fastglue.Request {
				testutil.SetAuthContext(r, f.workspace, f.actor)
				return r
			})
			router.PUT("/api/roles/{id}", local.Tenant((*App).UpdateRole))
			var req fasthttp.Request
			req.Header.SetMethod("PUT")
			req.SetRequestURI("/api/roles/" + f.role.String())
			req.Header.SetContentType("application/json")
			req.SetBodyString(`{"permissions":["chat:export"]}`)
			var ctx fasthttp.RequestCtx
			ctx.Init(&req, nil, nil)
			router.Handler()(&ctx)
			require.True(t, f.assigned, "the normal handler must have written the role association")
			if fail {
				require.Equal(t, 500, ctx.Response.StatusCode())
				require.Empty(t, f.evicted)
				require.Empty(t, f.published)
			} else {
				require.Equal(t, 200, ctx.Response.StatusCode(), string(ctx.Response.Body()))
				require.ElementsMatch(t, []string{rolePermissionsCachePrefix + f.role.String(), userPermissionsCachePrefix + f.staff.String(),
					userPermissionsCachePrefix + f.staff.String() + ":" + f.workspace.String()}, f.evicted)
				// Relay the serialized publisher output through both real subscriber
				// callbacks. The sender already notified its local hub.
				if assert.Len(t, f.published, 1) {
					event := &f.published[0]
					require.Equal(t, f.workspace, event.OrganizationID)
					require.Equal(t, &f.staff, event.UserID)
					local.receiveRealtimeEvent(event)
					peer.receiveRealtimeEvent(event)
				}
			}
			for _, tab := range tabs {
				tab.hub.BroadcastToUser(tab.org, tab.user, ws.WSMessage{Type: "end-of-test"})
				count := 0
			drain:
				for {
					select {
					case raw := <-tab.client.SendChan():
						var event ws.WSMessage
						require.NoError(t, json.Unmarshal(raw, &event))
						if event.Type == "end-of-test" {
							break drain
						}
						require.Equal(t, ws.TypePermissionsUpdated, event.Type)
						require.Equal(t, map[string]any{"message": "Your permissions have been updated"}, event.Payload)
						count++
					case <-time.After(2 * time.Second):
						t.Fatal("hub did not reach its sentinel")
					}
				}
				if !fail && tab.org == f.workspace && tab.user == f.staff {
					assert.Equal(t, 1, count, "selected workspace")
				} else {
					assert.Zero(t, count, "unaffected workspace or user")
				}
			}
		})
	}
}

func TestChatExportRoleWriteRejectsBeforeMutation(t *testing.T) {
	for _, tc := range []struct {
		name, catalog  string
		create, system bool
		keys           []string
		want           int
	}{
		{"create_missing", "missing", true, false, []string{"chat:export"}, 409},
		{"create_retired", "retired", true, false, []string{"chat:export"}, 409},
		{"update_missing", "missing", false, false, []string{"chat:export"}, 409},
		{"partial_selection", "partial", false, false, []string{"chat:read", "chat:export"}, 409},
		{"wrong_catalog_key", "mismatch", false, false, []string{"chat:export"}, 409},
		{"unavailable_catalog", "lookup", false, false, []string{"chat:export"}, 500},
		{"malformed", "skip", false, false, []string{" Chat : EXPORT "}, 400},
		{"extra_separator", "skip", true, false, []string{"chat::export"}, 400},
		{"malformed_companion", "skip", false, false, []string{"chat:export", "chat:read:extra"}, 400},
		{"mixed_alias", "skip", false, false, []string{"chat:export", "chat:EXPORT"}, 400},
		{"duplicate", "skip", false, false, []string{"chat:export", "chat:export"}, 400},
		{"duplicate_companion", "skip", true, false, []string{"chat:export", "chat:read", "chat:read"}, 400},
		{"system_role", "skip", false, true, []string{"chat:read", "chat:export"}, 403},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := &roleGrantFixture{
				t: t, workspace: uuid.New(), actor: uuid.New(), role: uuid.New(), permission: uuid.New(),
				refusal: tc.catalog, systemRole: tc.system,
			}
			pool := sql.OpenDB(f)
			t.Cleanup(func() { _ = pool.Close() })
			db, err := gorm.Open(postgres.New(postgres.Config{Conn: pool}), &gorm.Config{DisableAutomaticPing: true})
			require.NoError(t, err)
			cache := redis.NewClient(&redis.Options{Addr: "unused.invalid:6379", MaxRetries: -1})
			t.Cleanup(func() { _ = cache.Close() })
			cache.AddHook(f)
			app := &App{DB: db, Redis: cache, Log: testutil.NopLogger(),
				Config: &config.Config{Database: config.DatabaseConfig{RLSEnabled: true}}}
			router := fastglue.NewGlue()
			router.Before(func(r *fastglue.Request) *fastglue.Request {
				testutil.SetFullAuthContext(r, f.workspace, f.actor, nil, false)
				return r
			})
			router.POST("/api/roles", app.Tenant((*App).CreateRole))
			router.PUT("/api/roles/{id}", app.Tenant((*App).UpdateRole))
			var req fasthttp.Request
			req.Header.SetMethod("PUT")
			req.SetRequestURI("/api/roles/" + f.role.String())
			body := RoleRequest{Description: "must not change", IsDefault: true, Permissions: tc.keys}
			if tc.create {
				req.Header.SetMethod("POST")
				req.SetRequestURI("/api/roles")
				body.Name = "New staff role"
			}
			encoded, err := json.Marshal(body)
			require.NoError(t, err)
			req.Header.SetContentType("application/json")
			req.SetBody(encoded)
			var ctx fasthttp.RequestCtx
			ctx.Init(&req, nil, nil)
			router.Handler()(&ctx)
			require.Equal(t, tc.want, ctx.Response.StatusCode())
			require.Equal(t, tc.catalog != "skip", f.catalogRead)
			require.False(t, f.mutation || f.assigned || f.commitOK)
			require.Empty(t, f.evicted)
			require.Empty(t, f.published)
		})
	}
}
