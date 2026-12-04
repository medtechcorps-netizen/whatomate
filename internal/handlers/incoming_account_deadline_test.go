package handlers

// The recording driver exercises the actual incoming entry points and bridge
// SQL without a database. Physical lock release and replay remain PG tests.
import (
	"context"
	"database/sql"
	"database/sql/driver"
	"encoding/json"
	"errors"
	"io"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/shridarpatil/whatomate/internal/config"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/require"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

type incomingAccountRows struct {
	columns []string
	values  []driver.Value
}

func (r *incomingAccountRows) Columns() []string { return r.columns }
func (r *incomingAccountRows) Close() error      { return nil }
func (r *incomingAccountRows) Next(dest []driver.Value) error {
	if r.values == nil {
		return io.EOF
	}
	copy(dest, r.values)
	r.values = nil
	return nil
}

type incomingAccountDeadlineFixture struct {
	account      models.WhatsAppAccount
	shadow       uuid.UUID
	stages       []string
	contexts     []context.Context
	checking     bool
	afterContext context.Context
	afterPool    gorm.ConnPool
	authority    *whatsAppMessageAuthority
	stop         error
	blockShadow  bool
	cancelParent context.CancelFunc
}

func newIncomingAccountDeadlineFixture() *incomingAccountDeadlineFixture {
	return &incomingAccountDeadlineFixture{
		account: models.WhatsAppAccount{BaseModel: models.BaseModel{ID: uuid.New()},
			OrganizationID: uuid.New(), PhoneID: "synthetic-phone", BusinessID: "synthetic-business",
			Name: "synthetic-account", Status: "active", IsSMB: true},
		shadow: uuid.New(), stop: errors.New("stop after real incoming account acquisition"),
	}
}

func (d *incomingAccountDeadlineFixture) Driver() driver.Driver { return d }
func (d *incomingAccountDeadlineFixture) Open(string) (driver.Conn, error) {
	return d, nil
}
func (d *incomingAccountDeadlineFixture) Connect(context.Context) (driver.Conn, error) {
	return d, nil
}
func (d *incomingAccountDeadlineFixture) Prepare(string) (driver.Stmt, error) {
	return nil, errors.New("unexpected incoming fixture prepared statement")
}
func (d *incomingAccountDeadlineFixture) Close() error              { return nil }
func (d *incomingAccountDeadlineFixture) Begin() (driver.Tx, error) { return d, nil }
func (d *incomingAccountDeadlineFixture) BeginTx(context.Context, driver.TxOptions) (driver.Tx, error) {
	return d, nil
}
func (d *incomingAccountDeadlineFixture) Commit() error   { return nil }
func (d *incomingAccountDeadlineFixture) Rollback() error { return nil }
func (d *incomingAccountDeadlineFixture) record(stage string, ctx context.Context) {
	d.stages = append(d.stages, stage)
	d.contexts = append(d.contexts, ctx)
}
func (d *incomingAccountDeadlineFixture) ExecContext(ctx context.Context, query string, _ []driver.NamedValue) (driver.Result, error) {
	query = strings.ToLower(query)
	switch {
	case strings.Contains(query, "pg_advisory_xact_lock"), strings.Contains(query, "set_config"):
		return driver.RowsAffected(1), nil
	case strings.HasPrefix(query, `update "channel_accounts"`):
		d.record("ensure-refresh", ctx)
		return driver.RowsAffected(1), nil
	case query == "select 1":
		d.afterContext = ctx
		return driver.RowsAffected(1), nil
	default:
		return nil, errors.New("unexpected incoming fixture execution")
	}
}
func (d *incomingAccountDeadlineFixture) QueryContext(ctx context.Context, query string, _ []driver.NamedValue) (driver.Rows, error) {
	query = strings.ReplaceAll(strings.ToLower(strings.Join(strings.Fields(query), " ")), `"`, "")
	row := func(columns string, values ...driver.Value) (driver.Rows, error) {
		return &incomingAccountRows{strings.Fields(columns), values}, nil
	}
	switch {
	case strings.Contains(query, "messages") || strings.Contains(query, "inbound_events"):
		d.afterContext = ctx
		d.authority, _ = ctx.Value(whatsAppMessageAuthorityKey{}).(*whatsAppMessageAuthority)
		return nil, d.stop
	case strings.Contains(query, "as compliance"):
		return row("exists compliance invalid", true, false, false)
	case strings.Contains(query, "pg_catalog.pg_locks"):
		d.checking = true
		d.record("ensure-policy-owner", ctx)
		return row("exists", true)
	case strings.Contains(query, "from organizations"):
		if d.checking {
			d.record("ensure-organization", ctx)
		}
		return row("id", d.account.OrganizationID.String())
	case strings.Contains(query, "from whatsapp_accounts"):
		if d.checking {
			stage := "ensure-native"
			if strings.Contains(query, "select *") {
				stage = "authority-native"
			}
			d.record(stage, ctx)
		}
		return row("id organization_id phone_id business_id name status is_smb", d.account.ID.String(),
			d.account.OrganizationID.String(), d.account.PhoneID, d.account.BusinessID, d.account.Name, d.account.Status, d.account.IsSMB)
	case strings.Contains(query, "from channel_accounts"):
		stage := "ensure-shadow"
		if strings.Contains(query, "for share") {
			stage = "authority-shadow"
		}
		d.record(stage, ctx)
		if stage == "ensure-shadow" && d.blockShadow {
			if d.cancelParent != nil {
				d.cancelParent()
			}
			select {
			case <-ctx.Done():
				return nil, ctx.Err()
			case <-time.After(time.Second):
				return nil, d.stop
			}
		}
		metadata, _ := json.Marshal(map[string]string{"legacy_account_id": d.account.ID.String(), "legacy_account_name": d.account.Name})
		return row("id organization_id channel provider status external_account_id metadata config capabilities", d.shadow.String(),
			d.account.OrganizationID.String(), "whatsapp", "meta_legacy", "active", "legacy-account:"+d.account.ID.String(), metadata,
			[]byte(`{"reply_route":"chat","legacy_read_only":true,"outbound_enabled":false}`), []byte(`{"text":true}`))
	default:
		return nil, errors.New("unexpected incoming fixture query")
	}
}
func (d *incomingAccountDeadlineFixture) app(t *testing.T, parent context.Context) *App {
	t.Helper()
	pool := sql.OpenDB(d)
	t.Cleanup(func() { _ = pool.Close() })
	db, err := gorm.Open(postgres.New(postgres.Config{Conn: pool}), &gorm.Config{
		DisableAutomaticPing: true, Logger: logger.Default.LogMode(logger.Silent),
	})
	require.NoError(t, err)
	db = db.WithContext(parent)
	// Both ordinary incoming paths stop at their real next operation. The
	// callback observes the authority token and caller context after acquisition.
	require.NoError(t, db.Callback().Query().Before("gorm:query").Register("fixture:after-incoming-authority", func(tx *gorm.DB) {
		if tx.Statement.Table == "messages" || tx.Statement.Table == "inbound_events" ||
			strings.Contains(tx.Statement.SQL.String(), "message_owners") || strings.Contains(tx.Statement.SQL.String(), "UNION ALL") {
			d.afterContext = tx.Statement.Context
			d.afterPool = tx.Statement.ConnPool
			d.authority, _ = tx.Statement.Context.Value(whatsAppMessageAuthorityKey{}).(*whatsAppMessageAuthority)
			_ = tx.AddError(d.stop)
		}
	}))
	return &App{DB: db, Config: &config.Config{}, Log: testutil.NopLogger()}
}
func (d *incomingAccountDeadlineFixture) run(t *testing.T, app *App, route string) error {
	t.Helper()
	message := IncomingTextMessage{ID: "wamid.synthetic-account-acquisition", Type: "text"}
	switch route {
	case "authenticated":
		_, _, err := app.persistAuthenticatedIncomingMessageBeforeAck(d.account.PhoneID, message, "", strings.Repeat("a", 64))
		return err
	case "ordinary":
		_, _, err := app.persistIncomingMessageForAccountWithAdmission(d.account.PhoneID, message, "", &d.account, nil, nil)
		return err
	case "coexistence":
		return app.withCoexistencePhoneAccount(d.account.PhoneID, []string{message.ID}, func(scoped *App, _ *models.WhatsAppAccount) error {
			d.authority, _ = scoped.DB.Statement.Context.Value(whatsAppMessageAuthorityKey{}).(*whatsAppMessageAuthority)
			d.afterPool = scoped.DB.Statement.ConnPool
			return scoped.DB.Exec("SELECT 1").Error
		})
	default:
		t.Fatal("unknown fixture route")
		return nil
	}
}

func TestIncomingAccountDeadline_LiveEntryContexts(t *testing.T) {
	for _, route := range []string{"authenticated", "coexistence", "ordinary"} {
		for _, shorter := range []bool{false, true} {
			t.Run(route+"/shorter-parent-"+map[bool]string{false: "false", true: "true"}[shorter], func(t *testing.T) {
				parent := context.WithValue(context.Background(), incomingAccountDeadlineFixtureKey{}, "caller")
				if shorter {
					var cancel context.CancelFunc
					parent, cancel = context.WithTimeout(parent, 2*time.Second)
					defer cancel()
				}
				d := newIncomingAccountDeadlineFixture()
				app := d.app(t, parent)
				start := time.Now()
				err := d.run(t, app, route)
				if route == "coexistence" {
					require.NoError(t, err)
				} else {
					require.ErrorIs(t, err, d.stop)
				}
				require.Equal(t, []string{"ensure-policy-owner", "ensure-native", "ensure-organization", "ensure-shadow", "ensure-native", "ensure-refresh", "authority-shadow", "authority-native"}, d.stages)
				for i, ctx := range d.contexts {
					require.True(t, d.contexts[0] == ctx, "one incoming budget covers ensure and authority at stage %d", i)
					deadline, bounded := ctx.Deadline()
					require.True(t, bounded, "shadow acquisition cannot wait behind the tenant fence without a deadline")
					if shorter {
						want, _ := parent.Deadline()
						require.Equal(t, want, deadline)
					} else {
						require.False(t, deadline.Before(start.Add(incomingFenceWait)))
						require.False(t, deadline.After(time.Now().Add(incomingFenceWait)))
					}
					require.ErrorIs(t, ctx.Err(), context.Canceled)
				}
				require.NotNil(t, d.authority, "real next operation must retain the transaction authority")
				require.Equal(t, d.account.ID, d.authority.account.ID)
				require.Same(t, d.afterPool, d.authority.pool)
				require.True(t, d.authority.channelIDs[d.shadow])
				require.NoError(t, d.afterContext.Err())
				require.Equal(t, "caller", d.afterContext.Value(incomingAccountDeadlineFixtureKey{}))
				want, parentBound := parent.Deadline()
				got, afterBound := d.afterContext.Deadline()
				require.Equal(t, parentBound, afterBound)
				require.Equal(t, want, got, "the timer must not replace the owning transaction's context")
				require.NoError(t, parent.Err())
			})
		}
	}
}

type incomingAccountDeadlineFixtureKey struct{}

func TestIncomingAccountDeadline_ParentStopsShadowWait(t *testing.T) {
	for _, route := range []string{"authenticated", "coexistence", "ordinary"} {
		for _, canceled := range []bool{false, true} {
			t.Run(route+"/cancel-"+map[bool]string{false: "false", true: "true"}[canceled], func(t *testing.T) {
				parent, cancel := context.WithTimeout(context.Background(), 40*time.Millisecond)
				defer cancel()
				d := newIncomingAccountDeadlineFixture()
				d.blockShadow = true
				if canceled {
					d.cancelParent = cancel
				}
				err := d.run(t, d.app(t, parent), route)
				want := context.DeadlineExceeded
				if canceled {
					want = context.Canceled
				}
				require.ErrorIs(t, err, want)
				require.Contains(t, d.stages, "ensure-shadow")
				require.NotContains(t, d.stages, "authority-shadow")
				require.Nil(t, d.afterContext)
			})
		}
	}
}
