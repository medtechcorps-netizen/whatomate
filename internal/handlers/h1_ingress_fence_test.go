package handlers

// Ingress must relinquish a connection while a physical AI attempt owns the
// organization KEY SHARE guard. These tests use real PostgreSQL locks, the
// signed webhook admission path, and the real durable continuation processor.
// They do not contact Meta or an AI provider, or weaken tenant/policy checks.
import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/google/uuid"
	channelapi "github.com/shridarpatil/whatomate/internal/channel"
	"github.com/shridarpatil/whatomate/internal/database"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"gorm.io/gorm"
)

func h1IngressResolver(t *testing.T, shared *gorm.DB) {
	t.Helper()
	// Same synthetic RLS resolver used by the sustained fixture; the production
	// admission still resolves authority and sets the real tenant transaction.
	require.NoError(t, shared.Exec(`CREATE OR REPLACE FUNCTION public.rereply_resolve_whatsapp_org(p_phone_id text)
		RETURNS uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $function$
		SELECT organization_id FROM public.whatsapp_accounts
		WHERE BTRIM(phone_id)=BTRIM(p_phone_id) AND deleted_at IS NULL $function$`).Error)
}

func h1IngressFixture(t *testing.T, smb bool) (*App, *gorm.DB, *sql.DB, models.WhatsAppAccount) {
	t.Helper()
	app := webhookTestApp(t)
	shared := app.DB
	account := createCoexistenceAdmissionWebhookAccount(t, app)
	if !smb {
		require.NoError(t, shared.Model(&account).Update("is_smb", false).Error)
		account.IsSMB = false
	}
	pool, sqlPool := h1OpenPool(t, 10)
	app.DB = pool
	app.Config.Database.RLSEnabled = true
	h1IngressResolver(t, shared)
	return app, shared, sqlPool, account
}

func h1IngressHoldAIGuard(t *testing.T, shared *gorm.DB, org uuid.UUID) func() {
	t.Helper()
	tx := shared.Begin()
	require.NoError(t, tx.Error)
	var once sync.Once
	release := func() { once.Do(func() { _ = tx.Rollback().Error }) }
	t.Cleanup(release)
	require.NoError(t, database.LockOrganizationAIAttemptScope(tx, org))
	return release
}

func h1IngressWaiters(t *testing.T, shared *gorm.DB, want int) {
	t.Helper()
	require.Eventually(t, func() bool {
		var count int64
		err := shared.Raw(`SELECT count(*) FROM pg_stat_activity
			WHERE application_name='h1_pool_bound_test' AND wait_event_type='Lock'
			AND (query LIKE '%FOR UPDATE%' OR query LIKE '%pg_advisory_xact_lock%')`).Scan(&count).Error
		return err == nil && count == int64(want)
	}, 8*time.Second, 25*time.Millisecond, "the intended real organization fence must be waiting")
}

type h1IngressHTTPResult struct {
	status int
	err    error
}

func h1IngressSignedAsync(t *testing.T, app *App, body []byte, beforeJoin ...func()) <-chan h1IngressHTTPResult {
	t.Helper()
	req := testutil.NewRequest(t)
	req.RequestCtx.Request.Header.SetMethod("POST")
	req.RequestCtx.Request.Header.SetContentType("application/json")
	req.RequestCtx.Request.Header.Set("X-Hub-Signature-256", webhookTestSignature(body))
	req.RequestCtx.Request.SetBody(body)
	done := make(chan h1IngressHTTPResult, 1)
	joined := make(chan struct{})
	go func() {
		defer close(joined)
		err := app.WebhookHandler(req)
		done <- h1IngressHTTPResult{req.RequestCtx.Response.StatusCode(), err}
	}()
	t.Cleanup(func() {
		for _, release := range beforeJoin {
			release()
		}
		select {
		case <-joined:
			h1IngressJoin(t, app)
		case <-time.After(35 * time.Second):
			t.Error("signed webhook worker did not join during cleanup")
		}
	})
	return done
}

func h1IngressJoin(t *testing.T, app *App) {
	t.Helper()
	done := make(chan struct{})
	go func() { app.WaitForBackgroundTasks(); close(done) }()
	select {
	case <-done:
	case <-time.After(15 * time.Second):
		t.Fatal("webhook continuations did not join")
	}
}

func h1IngressCounts(t *testing.T, shared *gorm.DB, org uuid.UUID) map[string]int64 {
	t.Helper()
	counts := map[string]int64{}
	for name, model := range map[string]any{
		"contacts": &models.Contact{}, "messages": &models.Message{},
		"jobs": &models.ScheduledJob{}, "outbox": &models.OutboxEvent{},
		"reviews": &models.InboundEvent{}, "holds": &models.WhatsAppIdentityReviewHold{},
		"activity": &models.CustomerActivityEvent{},
	} {
		var count int64
		require.NoError(t, shared.Unscoped().Model(model).Where("organization_id = ?", org).Count(&count).Error)
		counts[name] = count
	}
	return counts
}

func TestH1IngressFence_WAMIDQueryDeadlineStaysLocal(t *testing.T) {
	for _, early := range []bool{false, true} {
		t.Run(fmt.Sprintf("shorter-parent-%t", early), func(t *testing.T) {
			org := uuid.New()
			account := models.WhatsAppAccount{OrganizationID: org}
			message := IncomingTextMessage{ID: "wamid.synthetic-fence"}
			db := dryRunPostgres(t)
			parent := context.Background()
			if early {
				var cancel context.CancelFunc
				parent, cancel = context.WithTimeout(parent, 2*time.Second)
				defer cancel()
			}
			db = db.WithContext(parent)
			// Mark this dry-run GORM session as the caller's existing transaction.
			db.Statement.ConnPool = &sql.Tx{}
			require.NoError(t, db.Callback().Query().Before("gorm:query").Register("fixture:account", func(tx *gorm.DB) {
				rows := tx.Statement.Dest.(*[]models.WhatsAppAccount)
				*rows = []models.WhatsAppAccount{account}
			}))
			var queryCtx context.Context
			stopped := errors.New("stop at the real WAMID fence")
			require.NoError(t, db.Callback().Raw().Before("gorm:raw").Register("fixture:wamid", func(tx *gorm.DB) {
				require.Contains(t, tx.Statement.SQL.String(), "pg_advisory_xact_lock")
				require.Equal(t, []any{database.WhatsAppIdentityReviewWAMIDFenceKey(org, message.ID)}, tx.Statement.Vars)
				queryCtx = tx.Statement.Context
				_ = tx.AddError(stopped)
			}))
			start := time.Now()
			app := &App{DB: db, tenantOrgID: org}
			_, _, err := app.persistIncomingMessageForAccountWithAdmission("synthetic-phone", message, "", nil, nil, nil)
			require.ErrorIs(t, err, stopped)
			require.NotNil(t, queryCtx)
			deadline, bounded := queryCtx.Deadline()
			require.True(t, bounded, "the workspace writer must not wait indefinitely for a WAMID holder")
			if early {
				original, _ := parent.Deadline()
				require.Equal(t, original, deadline)
			} else {
				require.False(t, deadline.Before(start.Add(20*time.Second)))
				require.False(t, deadline.After(time.Now().Add(20*time.Second)))
			}
			require.ErrorIs(t, queryCtx.Err(), context.Canceled)
			require.NoError(t, parent.Err(), "releasing a fence timer must not cancel the owning transaction")
		})
	}
}

func TestH1IngressFence_AccountAuthorityLockContext(t *testing.T) {
	for _, mode := range []string{"incoming", "shorter-parent", "lock-error", "other-caller"} {
		t.Run(mode, func(t *testing.T) {
			account := models.WhatsAppAccount{BaseModel: models.BaseModel{ID: uuid.New()}, OrganizationID: uuid.New(), PhoneID: "synthetic-phone"}
			parent := context.Background()
			if mode == "shorter-parent" {
				var cancel context.CancelFunc
				parent, cancel = context.WithTimeout(parent, 5*time.Second)
				defer cancel()
			}
			db := dryRunPostgres(t).WithContext(parent)
			db.Statement.ConnPool = &sql.Tx{}
			app := &App{DB: db, tenantOrgID: account.OrganizationID}
			var contexts []context.Context
			var tables []string
			require.NoError(t, db.Callback().Query().After("gorm:query").Register("fixture:authority-lock", func(tx *gorm.DB) {
				require.Contains(t, tx.Statement.SQL.String(), "FOR SHARE")
				contexts = append(contexts, tx.Statement.Context)
				tables = append(tables, tx.Statement.Table)
				if row, ok := tx.Statement.Dest.(*models.WhatsAppAccount); ok {
					if mode == "lock-error" {
						_ = tx.AddError(context.DeadlineExceeded)
						return
					}
					*row = account
					tx.RowsAffected = 1
				}
			}))
			start := time.Now()
			var err error
			if mode == "other-caller" {
				err = app.prepareWhatsAppMessageAuthority(&account)
			} else {
				err = app.prepareWhatsAppMessageAuthorityWithin(&account, incomingFenceWait)
			}
			require.Equal(t, []string{"channel_accounts", "whatsapp_accounts"}, tables)
			require.True(t, contexts[0] == contexts[1], "one budget covers both locks")
			deadline, bounded := contexts[0].Deadline()
			if mode == "other-caller" {
				require.False(t, bounded)
			} else {
				require.True(t, bounded, "incoming account row waits must release workspace capacity")
				if mode == "shorter-parent" {
					parentDeadline, _ := parent.Deadline()
					require.Equal(t, parentDeadline, deadline)
				} else {
					require.False(t, deadline.Before(start.Add(incomingFenceWait)))
					require.False(t, deadline.After(time.Now().Add(incomingFenceWait)))
				}
				require.ErrorIs(t, contexts[0].Err(), context.Canceled)
			}
			authority, _ := app.DB.Statement.Context.Value(whatsAppMessageAuthorityKey{}).(*whatsAppMessageAuthority)
			if mode == "lock-error" {
				require.ErrorIs(t, err, context.DeadlineExceeded)
				require.Nil(t, authority)
			} else {
				require.NoError(t, err)
				require.NotNil(t, authority)
				require.Equal(t, account.ID, authority.account.ID)
				require.Same(t, db.Statement.ConnPool, authority.pool)
			}
			require.NoError(t, app.DB.Statement.Context.Err())
			actualDeadline, actualBound := app.DB.Statement.Context.Deadline()
			parentDeadline, parentBound := parent.Deadline()
			require.Equal(t, parentBound, actualBound)
			require.Equal(t, parentDeadline, actualDeadline)
		})
	}
}

func TestH1IngressFence_AuthenticatedTimeoutRollsBackAndReplays(t *testing.T) {
	for _, route := range []string{"classic", "coexistence", "coexistence-wamid", "classic-account", "coexistence-shadow"} {
		t.Run(route, func(t *testing.T) {
			app, shared, pool, account := h1IngressFixture(t, strings.HasPrefix(route, "coexistence"))
			wamid := "wamid.h1-ingress-" + uuid.NewString()
			body := coexistenceAdmissionInboundBody(account, wamid,
				coexistenceAdmissionTestPhone(), "US."+testutil.NewTestGraphObjectID()[:20], "Synthetic ingress")
			before := h1IngressCounts(t, shared, account.OrganizationID)
			var release func()
			independentAccount := account
			var accountHolderPID int
			var shadowBefore models.ChannelAccount
			if route == "coexistence-shadow" {
				// Pre-existing mirror owns only this shadow row. Admission takes
				// its policy fence first, then must bound the actual shadow wait.
				require.NoError(t, shared.Transaction(func(tx *gorm.DB) error {
					if err := database.LockOrganizationPolicyScope(tx, account.OrganizationID); err != nil {
						return err
					}
					_, err := channelapi.EnsureLegacyMetaWhatsAppAccount(tx, channelapi.LegacyMetaAccountRef{
						ID: account.ID, OrganizationID: account.OrganizationID, Name: account.Name, Status: account.Status,
					})
					return err
				}))
				require.NoError(t, shared.Where("organization_id=? AND external_account_id=?",
					account.OrganizationID, "legacy-account:"+account.ID.String()).First(&shadowBefore).Error)
			}
			if route == "coexistence-wamid" || route == "classic-account" || route == "coexistence-shadow" {
				holder := shared.Begin()
				require.NoError(t, holder.Error)
				var once sync.Once
				release = func() { once.Do(func() { _ = holder.Rollback().Error }) }
				t.Cleanup(release)
				if route == "classic-account" || route == "coexistence-shadow" {
					// Same tenant/account row lock as ordinary subscription recovery.
					if route == "classic-account" {
						require.NoError(t, holder.Raw(`SELECT pg_backend_pid() FROM whatsapp_accounts
							WHERE id=? AND organization_id=? FOR UPDATE`, account.ID, account.OrganizationID).Scan(&accountHolderPID).Error)
					} else {
						require.NoError(t, holder.Raw(`SELECT pg_backend_pid() FROM channel_accounts
							WHERE id=? AND organization_id=? FOR UPDATE`, shadowBefore.ID, account.OrganizationID).Scan(&accountHolderPID).Error)
					}
					require.Positive(t, accountHolderPID)
					independentAccount.ID = uuid.New()
					independentAccount.Name = "independent-" + independentAccount.ID.String()
					independentAccount.PhoneID = testutil.NewTestGraphObjectID()
					independentAccount.BusinessID = testutil.NewTestGraphObjectID()
					independentAccount.IsSMB = false
					require.NoError(t, shared.Create(&independentAccount).Error)
				} else {
					require.NoError(t, database.LockWhatsAppWAMIDScopes(holder, account.OrganizationID, wamid))
				}
			} else {
				release = h1IngressHoldAIGuard(t, shared, account.OrganizationID)
			}
			started := time.Now()
			done := h1IngressSignedAsync(t, app, body, release)
			if route == "classic-account" || route == "coexistence-shadow" {
				queryPattern := "%whatsapp_accounts%FOR SHARE%"
				if route == "coexistence-shadow" {
					queryPattern = "%channel_accounts%FOR UPDATE%"
				}
				require.Eventually(t, func() bool {
					var blocked bool
					err := shared.Raw(`SELECT EXISTS (SELECT 1 FROM pg_stat_activity
						WHERE application_name='h1_pool_bound_test' AND wait_event_type='Lock'
						AND ? = ANY(pg_blocking_pids(pid)) AND query LIKE ?)`,
						accountHolderPID, queryPattern).Scan(&blocked).Error
					return err == nil && blocked
				}, 8*time.Second, 25*time.Millisecond, "authenticated intake must wait on the exact row holder")
			} else {
				h1IngressWaiters(t, shared, 1)
			}
			if route == "coexistence-wamid" || route == "classic-account" || route == "coexistence-shadow" {
				h1CapacityWaitQueue(t, &app.continuationAdmission, 1, 0)
				stats := pool.Stats()
				require.Equal(t, 1, stats.InUse)
				require.Greater(t, stats.MaxOpenConnections, stats.InUse,
					"the intake is blocked on its SQL lock with spare database capacity")
			}
			var result h1IngressHTTPResult
			select {
			case result = <-done:
			case <-time.After(28 * time.Second):
				// Baseline must be allowed to unwind before reporting the failure.
				release()
				select {
				case <-done:
					h1IngressJoin(t, app)
				case <-time.After(15 * time.Second):
					t.Fatal("baseline admission did not unwind after the guard was released")
				}
				t.Fatal("INGRESS_FENCE_UNBOUNDED: signed admission held its connection beyond the 20s fence budget")
			}
			require.NoError(t, result.err)
			require.Equal(t, http.StatusServiceUnavailable, result.status, "no ACK before durable admission")
			assert.GreaterOrEqual(t, time.Since(started), 19*time.Second, "real production deadline was exercised")
			assert.Less(t, time.Since(started), 28*time.Second)
			assert.Equal(t, before, h1IngressCounts(t, shared, account.OrganizationID), "failed admission rolls back all tenant writes")
			if route == "coexistence-shadow" {
				var shadowAfter models.ChannelAccount
				require.NoError(t, shared.First(&shadowAfter, "id=? AND organization_id=?", shadowBefore.ID, account.OrganizationID).Error)
				assert.Equal(t, shadowBefore, shadowAfter, "timeout cannot partially refresh the retained shadow")
			}
			require.Eventually(t, func() bool { return pool.Stats().InUse == 0 }, 3*time.Second, 20*time.Millisecond)
			if route == "coexistence-wamid" || route == "classic-account" || route == "coexistence-shadow" {
				h1CapacityWaitQueue(t, &app.continuationAdmission, 0, 0)
				other := coexistenceAdmissionInboundBody(independentAccount, "wamid.independent-"+uuid.NewString(),
					coexistenceAdmissionTestPhone(), "US."+testutil.NewTestGraphObjectID()[:20], "Independent message")
				require.Equal(t, http.StatusOK, signedWebhookStatusCode(t, app, other),
					"another incoming message must commit while the original lock remains held")
				h1IngressJoin(t, app)
				afterOther := h1IngressCounts(t, shared, account.OrganizationID)
				require.Equal(t, before["messages"]+1, afterOther["messages"])
				before = afterOther
			}
			release()
			require.Equal(t, http.StatusOK, signedWebhookStatusCode(t, app, body), "same WAMID retries successfully")
			h1IngressJoin(t, app)
			after := h1IngressCounts(t, shared, account.OrganizationID)
			assert.EqualValues(t, before["contacts"]+1, after["contacts"])
			assert.EqualValues(t, before["messages"]+1, after["messages"])
			assert.EqualValues(t, before["jobs"]+1, after["jobs"])
			require.Equal(t, http.StatusOK, signedWebhookStatusCode(t, app, body))
			h1IngressJoin(t, app)
			assert.Equal(t, after, h1IngressCounts(t, shared, account.OrganizationID), "duplicate WAMID cannot recreate any effect")
		})
	}
}

func TestH1IngressFence_EarlyReleaseDoesNotCancelOwningTransaction(t *testing.T) {
	app, shared, _, account := h1IngressFixture(t, true)
	var fired atomic.Bool
	name := "h1:ingress_after_fence:" + uuid.NewString()
	require.NoError(t, app.DB.Callback().Create().Before("gorm:create").Register(name, func(tx *gorm.DB) {
		if tx.Statement.Schema == nil || tx.Statement.Schema.Table != "messages" || !fired.CompareAndSwap(false, true) {
			return
		}
		// The successful lock's deadline/cancel must not become the owning
		// transaction context, even when later work outlives that deadline.
		time.Sleep(21 * time.Second)
		if err := tx.Statement.Context.Err(); err != nil {
			_ = tx.AddError(fmt.Errorf("owning transaction inherited fence cancellation: %w", err))
		}
	}))
	t.Cleanup(func() { _ = app.DB.Callback().Create().Remove(name) })
	release := h1IngressHoldAIGuard(t, shared, account.OrganizationID)
	body := coexistenceAdmissionInboundBody(account, "wamid.h1-early-"+uuid.NewString(),
		coexistenceAdmissionTestPhone(), "US."+testutil.NewTestGraphObjectID()[:20], "Synthetic early release")
	done := h1IngressSignedAsync(t, app, body, release)
	h1IngressWaiters(t, shared, 1)
	release()
	select {
	case result := <-done:
		require.NoError(t, result.err)
		require.Equal(t, http.StatusOK, result.status)
	case <-time.After(35 * time.Second):
		t.Fatal("early release did not leave a usable owning transaction")
	}
	require.True(t, fired.Load())
	h1IngressJoin(t, app)
	assert.EqualValues(t, 1, h1IngressCounts(t, shared, account.OrganizationID)["messages"])
}

func TestH1IngressFence_CapturedAIResultSurvivesPoolPressure(t *testing.T) {
	env := h1HandoverFixture(t, h1HandoverOptions{})
	h1IngressResolver(t, env.shared)
	entered, finish := make(chan struct{}), make(chan struct{})
	var finishOnce sync.Once
	finishAI := func() { finishOnce.Do(func() { close(finish) }) }
	t.Cleanup(finishAI)
	var computations atomic.Int32
	dispatchErrors := make(chan error, 1)
	env.processor.process = func(_ context.Context, execution *App, work *persistedIncomingMessage) (processErr error) {
		// ProcessMessage may successfully record a failed/manual-review job and
		// return nil. Retain the dispatch error independently of settlement.
		defer func() { dispatchErrors <- processErr }()
		result, err := execution.runInboundContinuationCapturedAction("h1-ingress-ai", func() models.JSONB {
			computations.Add(1)
			close(entered)
			<-finish
			return models.JSONB{"answer": "Synthetic captured answer"}
		})
		if err != nil {
			return err
		}
		return execution.sendAndSaveTextMessage(&work.Account, &work.Contact, result["answer"].(string))
	}
	aiDone := make(chan error, 1)
	var running sync.WaitGroup
	t.Cleanup(func() {
		finishAI()
		joined := make(chan struct{})
		go func() { running.Wait(); close(joined) }()
		select {
		case <-joined:
			h1IngressJoin(t, env.app)
		case <-time.After(65 * time.Second):
			t.Error("AI and ingress workers did not join during cleanup")
		}
	})
	running.Add(1)
	go func() { defer running.Done(); aiDone <- env.run(t, env.baseTime) }()
	select {
	case <-entered:
	case <-time.After(10 * time.Second):
		t.Fatal("real durable AI guard and claim were not established")
	}
	gate := &env.app.rootApp().continuationAdmission
	gate.mu.Lock()
	continuationWeight := gate.used
	gate.mu.Unlock()
	require.Equal(t, 3, continuationWeight, "the custom callback reserves its actual outer/guard/provider demand")
	type admissionResult struct {
		index     int
		work      *persistedIncomingMessage
		duplicate bool
		err       error
	}
	results := make(chan admissionResult, 8)
	messages := make([]IncomingTextMessage, 8)
	for i := range messages {
		messages[i] = inboundContinuationTextMessage(t, "wamid.h1-pressure-"+uuid.NewString(),
			coexistenceAdmissionTestPhone(), "Synthetic concurrent ingress")
		message := messages[i]
		index := i
		running.Add(1)
		go func() {
			defer running.Done()
			work, duplicate, err := env.app.persistAuthenticatedIncomingMessageBeforeAck(
				env.account.PhoneID, message, "Synthetic ingress", strings.Repeat("a", 64))
			results <- admissionResult{index, work, duplicate, err}
		}()
	}
	// All eight deliveries remain. Their discovery queries release SQL and
	// global credits before the same-organization writer queue. One ingress
	// can wait at the real SQL fence; the other seven own neither resource.
	// The custom callback retains its ordinary outer+guard shape.
	budget := env.sqlPool.Stats().MaxOpenConnections - inboundContinuationProgressAllowance
	granted := 1
	require.Greater(t, budget-continuationWeight, granted, "organization serialization must be exercised with spare global credits")
	require.Greater(t, granted, 0)
	require.Less(t, granted, len(messages), "the fixture must exercise both admitted and queued ingress")
	queued := len(messages) - granted
	h1IngressWaiters(t, env.shared, granted)
	require.Eventually(t, func() bool {
		gate.mu.Lock()
		defer gate.mu.Unlock()
		if gate.used != continuationWeight+granted || len(gate.waiters) != queued {
			return false
		}
		for _, waiter := range gate.waiters {
			if waiter.organization != env.org.ID.String() || waiter.mode != inboundContinuationWriter {
				return false
			}
		}
		return true
	}, 3*time.Second, 10*time.Millisecond, "all eight ingresses must reach either the real DB fence or the pre-DB admission queue")
	require.Equal(t, granted+2, env.sqlPool.Stats().InUse, "queued ingress cannot retain a SQL connection; outer continuation and physical guard account for the other two")
	require.LessOrEqual(t, env.sqlPool.Stats().InUse, env.sqlPool.Stats().MaxOpenConnections-inboundContinuationProgressAllowance, "independent result persistence retains real pool headroom")
	finishedAt := time.Now()
	finishAI()
	var aiErr error
	select {
	case aiErr = <-aiDone:
	case <-time.After(65 * time.Second):
		t.Fatal("captured result/continuation did not settle within its bounded waits")
	}
	admitted := make([]bool, len(messages))
	refused := 0
	for range messages {
		select {
		case result := <-results:
			if result.err != nil {
				refused++
				assert.Nil(t, result.work, "failed ingress exposes no uncommitted work")
				assert.True(t, errors.Is(result.err, context.DeadlineExceeded) || strings.Contains(result.err.Error(), "lock incoming organization admission"), "only a known bounded pre-ACK admission refusal is expected")
			} else {
				// Once the AI guard releases, remaining in-budget admissions
				// may legitimately win the lock instead of timing out.
				assert.NotNil(t, result.work)
				admitted[result.index] = true
			}
			assert.False(t, result.duplicate)
		case <-time.After(15 * time.Second):
			t.Fatal("ingress did not unwind after the physical guard ended")
		}
	}
	require.NoError(t, aiErr, "durable continuation settlement must succeed")
	require.NoError(t, <-dispatchErrors, "CAPTURED_RESULT_STARVED: a computed AI result must not become manual review behind ingress fences")
	// Admission headroom can now persist the captured result without waiting for
	// an ingress timeout. The separate authenticated-timeout regression still
	// proves rollback and redelivery for a real 20s fence expiry.
	t.Logf("eight ingress outcomes: admitted=%d refused=%d", len(messages)-refused, refused)
	assert.Less(t, time.Since(finishedAt), 40*time.Second, "ingress releases capacity before the existing 45s ledger bound")
	assert.EqualValues(t, 1, computations.Load())
	assert.EqualValues(t, 1, env.calls.Load())
	job := loadInboundContinuationJob(t, &App{DB: env.shared}, env.org.ID, env.work.Persisted.ID)
	assert.Equal(t, models.ScheduledJobStatusCompleted, job.Status)
	var actions []models.ScheduledJob
	require.NoError(t, env.shared.Where("organization_id = ? AND kind = ? AND aggregate_id = ?",
		env.org.ID, inboundContinuationActionJobKind, env.work.Persisted.ID).Find(&actions).Error)
	require.Len(t, actions, 2, "computed result and delivered reply both have durable action records")
	for _, action := range actions {
		assert.Equal(t, inboundActionStateResolved, action.Payload["state"])
	}
	require.NoError(t, env.run(t, env.baseTime.Add(time.Second)))
	assert.EqualValues(t, 1, computations.Load(), "duplicate continuation cannot rerun the AI")
	assert.EqualValues(t, 1, env.calls.Load(), "duplicate continuation cannot resend the reply")
	for i, message := range messages {
		work, duplicate, err := env.app.persistAuthenticatedIncomingMessageBeforeAck(
			env.account.PhoneID, message, "Synthetic ingress", strings.Repeat("a", 64))
		require.NoError(t, err)
		require.Equal(t, admitted[i], duplicate)
		if !admitted[i] {
			require.NotNil(t, work)
		}
		_, duplicate, err = env.app.persistAuthenticatedIncomingMessageBeforeAck(
			env.account.PhoneID, message, "Synthetic ingress", strings.Repeat("a", 64))
		require.NoError(t, err)
		require.True(t, duplicate, "same WAMID is accepted only once after capacity returns")
	}
	h1RequireLiveAfterRun(t, env)
}

func TestIncomingWAMIDBatchUsesOneDeadline(t *testing.T) {
	org := uuid.New()
	db := dryRunPostgres(t)
	var queries []context.Context
	var keys []any
	require.NoError(t, db.Callback().Raw().Before("gorm:raw").Register("fixture:ordered_wamids", func(tx *gorm.DB) {
		queries = append(queries, tx.Statement.Context)
		keys = append(keys, tx.Statement.Vars...)
	}))
	start := time.Now()
	require.NoError(t, lockIncomingWAMIDScopes(db, org, "b", "a", "b"))
	require.Equal(t, []any{
		database.WhatsAppIdentityReviewWAMIDFenceKey(org, "a"),
		database.WhatsAppIdentityReviewWAMIDFenceKey(org, "b"),
	}, keys)
	require.Len(t, queries, 2)
	firstDeadline, ok := queries[0].Deadline()
	require.True(t, ok)
	secondDeadline, ok := queries[1].Deadline()
	require.True(t, ok)
	require.Equal(t, firstDeadline, secondDeadline)
	require.False(t, firstDeadline.Before(start.Add(incomingFenceWait)))
	require.False(t, firstDeadline.After(time.Now().Add(incomingFenceWait)))
	require.ErrorIs(t, queries[0].Err(), context.Canceled)
	require.NoError(t, db.Statement.Context.Err())
}

func TestCoexistenceBatchPolicyTimeoutRollsBackAndReplays(t *testing.T) {
	for _, blocked := range []string{"selector", "organization", "second-wamid"} {
		t.Run(blocked, func(t *testing.T) {
			app, shared, pool, account := h1IngressFixture(t, true)
			org := account.OrganizationID
			before := h1IngressCounts(t, shared, org)
			prefix := "wamid.coex-batch-" + uuid.NewString()
			wamids := []string{prefix + "-a", prefix + "-b"}
			at := time.Now().UTC()
			body := retryPOSTBody(t, account, []map[string]any{
				retryPOSTEchoChange(account, retryPOSTEcho(wamids[0], at), retryPOSTEcho(wamids[1], at)),
			})

			holder := shared.Begin()
			require.NoError(t, holder.Error)
			var once sync.Once
			release := func() { once.Do(func() { _ = holder.Rollback().Error }) }
			t.Cleanup(release)
			var pid int
			require.NoError(t, holder.Raw("SELECT pg_backend_pid()").Scan(&pid).Error)
			query := "%FOR UPDATE%"
			switch blocked {
			case "second-wamid":
				query = "%pg_advisory_xact_lock%"
				require.NoError(t, database.LockWhatsAppWAMIDScopes(holder, org, wamids[1]))
			case "selector":
				query = "%pg_advisory_xact_lock%"
				require.NoError(t, holder.Exec("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))",
					database.WhatsAppIdentityReviewContactSelectorFenceKey(org)).Error)
			case "organization":
				require.NoError(t, database.LockOrganizationAIAttemptScope(holder, org))
			}
			start := time.Now()
			done := h1IngressSignedAsync(t, app, body, release)
			require.Eventually(t, func() bool {
				var waiting int
				err := shared.Raw(`SELECT count(*) FROM pg_stat_activity WHERE application_name='h1_pool_bound_test'
					AND wait_event_type='Lock' AND ? = ANY(pg_blocking_pids(pid)) AND query LIKE ?`, pid, query).Scan(&waiting).Error
				return err == nil && waiting == 1
			}, 8*time.Second, 25*time.Millisecond)
			if blocked == "second-wamid" {
				var firstAvailable bool
				require.NoError(t, shared.Raw("SELECT pg_try_advisory_xact_lock(hashtextextended(?, 0))",
					database.WhatsAppIdentityReviewWAMIDFenceKey(org, wamids[0])).Scan(&firstAvailable).Error)
				require.False(t, firstAvailable, "the batch holds its first message while waiting for the second")
			}
			select {
			case got := <-done:
				require.NoError(t, got.err)
				require.Equal(t, http.StatusServiceUnavailable, got.status)
			case <-time.After(time.Until(start.Add(28 * time.Second))):
				t.Fatal("signed Coexistence batch kept its connection beyond the 20-second fence budget")
			}
			require.GreaterOrEqual(t, time.Since(start), 19*time.Second)
			require.Equal(t, before, h1IngressCounts(t, shared, org))
			require.Eventually(t, func() bool { return pool.Stats().InUse == 0 }, 3*time.Second, 20*time.Millisecond)
			// The holder still owns its original lock. The failed batch must
			// have released every message lock it acquired before timing out.
			for _, wamid := range wamids {
				var free bool
				require.NoError(t, shared.Raw("SELECT pg_try_advisory_xact_lock(hashtextextended(?, 0))",
					database.WhatsAppIdentityReviewWAMIDFenceKey(org, wamid)).Scan(&free).Error)
				require.Equal(t, blocked != "second-wamid" || wamid != wamids[1], free)
			}

			release()
			require.Equal(t, http.StatusOK, signedWebhookStatusCode(t, app, body))
			h1IngressJoin(t, app)
			for _, wamid := range wamids {
				var owners int64
				require.NoError(t, shared.Model(&models.Message{}).Where(
					"organization_id = ? AND whats_app_account = ? AND whats_app_message_id = ?",
					org, account.Name, wamid).Count(&owners).Error)
				require.EqualValues(t, 1, owners)
			}
			after := h1IngressCounts(t, shared, org)
			require.Equal(t, http.StatusOK, signedWebhookStatusCode(t, app, body))
			h1IngressJoin(t, app)
			require.Equal(t, after, h1IngressCounts(t, shared, org))
		})
	}
}
