package handlers_test

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/shridarpatil/whatomate/internal/database"
	"github.com/shridarpatil/whatomate/internal/models"
	appwebsocket "github.com/shridarpatil/whatomate/internal/websocket"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/require"
	"github.com/valyala/fasthttp"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

type legacyReceiptUpdateTrace struct {
	logger.Interface
	mu     sync.Mutex
	events []string
}

func (trace *legacyReceiptUpdateTrace) Trace(ctx context.Context, start time.Time, sql func() (string, int64), err error) {
	if err != nil {
		query, _ := sql()
		var pgErr *pgconn.PgError
		typed := errors.As(err, &pgErr)
		var event string
		if strings.HasPrefix(query, `UPDATE "messages" SET `) && typed {
			switch {
			case pgErr.Code == "55P03" && strings.Contains(pgErr.Message, `relation "organizations"`):
				event = "org-row-nowait"
			case pgErr.Code == "55P03" && pgErr.Message == "WhatsApp WAMID admission is busy; retry the complete transaction":
				event = "receipt-nowait"
			case pgErr.Code == "23505" && pgErr.ConstraintName == "uq_whatsapp_wamid_message_owner":
				event = "other-durable-owner"
			default:
				event = "unexpected-message-update:" + pgErr.Code
			}
		} else if strings.HasPrefix(query, "SELECT pg_catalog.pg_advisory_xact_lock(") &&
			errors.Is(ctx.Err(), context.DeadlineExceeded) && (errors.Is(err, context.DeadlineExceeded) || (typed && pgErr.Code == "57014")) {
			event = "receipt-wait-deadline"
		}
		if event != "" {
			trace.mu.Lock()
			trace.events = append(trace.events, event)
			trace.mu.Unlock()
		}
	}
	trace.Interface.Trace(ctx, start, sql, err)
}

func (trace *legacyReceiptUpdateTrace) snapshot() []string {
	trace.mu.Lock()
	defer trace.mu.Unlock()
	return append([]string(nil), trace.events...)
}

// Use the real route and the existing loopback Meta fixture. All four sessions use
// the synthetic test database: provider/recovery, org fence, receipt owner and observer.
func TestLegacyWhatsAppReplyRecoversAfterOrganizationAndReceiptContention(t *testing.T) {
	for _, mode := range []string{"released", "different_durable_owner", "settled_same_row", "recovery_deadline"} {
		t.Run(mode, func(t *testing.T) { checkLegacyReplyReceiptContention(t, mode) })
	}
}

func checkLegacyReplyReceiptContention(t *testing.T, mode string) {
	t.Helper()
	f := newLegacyReplyFixture(t)
	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()
	db := f.app.DB.WithContext(ctx)
	trace := &legacyReceiptUpdateTrace{Interface: f.app.DB.Logger}
	f.app.DB = f.app.DB.Session(&gorm.Session{Logger: trace})
	var audience *appwebsocket.Client
	if mode == "settled_same_row" {
		hub := appwebsocket.NewHub(testutil.NopLogger())
		go hub.Run()
		f.app.WSHub = hub
		audience = appwebsocket.NewClient(hub, nil, uuid.New(), f.organization.ID)
		hub.Register(audience)
		t.Cleanup(func() { hub.Unregister(audience) })
		require.Eventually(t, func() bool { return hub.GetClientCount() == 1 }, 2*time.Second, 10*time.Millisecond)
	}

	wamid := f.mock.nextMessageID
	body, key := "Synthetic receipt under contention", "receipt-recovery-"+uuid.NewString()
	request := legacyReplyRequestWithKey(t, f, body, key)

	inProvider, release := make(chan struct{}), make(chan struct{})
	var entered, released sync.Once
	releaseProvider := func() { released.Do(func() { close(release) }) }
	f.mock.messageHook = func() { entered.Do(func() { close(inProvider) }); <-release }
	done := make(chan struct{})
	var routeErr error
	go func() { defer close(done); routeErr = f.app.SendLegacyWhatsAppConversationReply(request) }()
	defer func() {
		releaseProvider()
		select {
		case <-done:
		case <-time.After(15 * time.Second):
			t.Error("reply route failed to terminate")
		}
	}()
	select {
	case <-inProvider:
	case <-done:
		t.Fatalf("reply ended before provider request: %v", routeErr)
	case <-ctx.Done():
		t.Fatal("reply did not reach loopback provider")
	}

	// The pre-provider claim is already committed. Record exactly which row must survive.
	pending := func() models.Message {
		var rows []models.Message
		require.NoError(t, db.Unscoped().Where("organization_id = ? AND inbox_conversation_id = ? AND direction = ?", f.organization.ID, f.conversation.ID, models.DirectionOutgoing).Find(&rows).Error)
		require.Len(t, rows, 1)
		require.Equal(t, key, rows[0].Metadata["idempotency_key"])
		require.Equal(t, "omnichannel_legacy_whatsapp", rows[0].Metadata["send_surface"])
		require.Equal(t, f.selected.ID.String(), rows[0].Metadata["legacy_whatsapp_account_id"])
		require.Equal(t, &f.user.ID, rows[0].SentByUserID)
		require.Equal(t, body, rows[0].Content)
		require.False(t, rows[0].DeletedAt.Valid)
		return rows[0]
	}
	claim := pending()
	require.Equal(t, models.MessageStatusPending, claim.Status)
	require.Empty(t, claim.WhatsAppMessageID)

	owner := db.Begin()
	require.NoError(t, owner.Error)
	defer owner.Rollback()
	require.NoError(t, database.LockWhatsAppWAMIDScopes(owner, f.organization.ID, wamid))
	var holderPID int
	require.NoError(t, owner.Raw("SELECT pg_backend_pid()").Row().Scan(&holderPID))
	fence := holdLegacyReplyAdmissionFence(ctx, t, f)
	require.NotEqual(t, holderPID, fence.pid)
	shadowed := make(chan struct{})
	var shadowErr error
	go func() { defer close(shadowed); shadowErr = fence.ensureShadow(f) }()
	defer func() {
		releaseProvider()
		select {
		case <-shadowed:
		case <-ctx.Done():
		}
		_ = fence.tx.Rollback().Error
	}()
	require.Eventually(t, func() bool { return fence.waiting(db) }, 5*time.Second, 10*time.Millisecond, "org fence must wait for the shadow held across provider I/O")
	releaseProvider()
	select {
	case <-shadowed:
	case <-ctx.Done():
		t.Fatal("provider transaction did not surrender the shadow")
	}
	require.NoError(t, shadowErr)
	require.Eventually(t, func() bool { _, waiting := fence.waiter(db); return waiting }, 4*time.Second, 10*time.Millisecond, "ordinary DB-only recovery should queue for the original fence")
	require.Equal(t, []string{"org-row-nowait"}, trace.snapshot())
	require.NoError(t, fence.tx.Commit().Error)

	// Confirm both the exact 64-bit advisory key and who is blocking whom. This is
	// the fresh DB-only recovery, after the first DB-only update rolled back.
	var waitingPID int
	lockKey := database.WhatsAppIdentityReviewWAMIDFenceKey(f.organization.ID, wamid)
	require.Eventually(t, func() bool {
		return db.Raw(`SELECT waiter.pid FROM pg_catalog.pg_locks holder
			JOIN pg_catalog.pg_locks waiter USING (locktype,database,classid,objid,objsubid)
			JOIN pg_catalog.pg_stat_activity activity ON activity.pid=waiter.pid
			WHERE holder.pid=? AND holder.granted AND NOT waiter.granted
			AND holder.locktype='advisory' AND holder.objsubid=1
			AND holder.classid::bigint=((pg_catalog.hashtextextended(?,0)>>32)&4294967295)
			AND holder.objid::bigint=(pg_catalog.hashtextextended(?,0)&4294967295)
			AND activity.wait_event_type='Lock' AND activity.wait_event='advisory'
			AND holder.pid=ANY(pg_catalog.pg_blocking_pids(waiter.pid))`, holderPID, lockKey, lockKey).Row().Scan(&waitingPID) == nil
	}, 4*time.Second, 10*time.Millisecond, "fresh receipt recovery never waited on the captured WAMID")
	require.NotEqual(t, waitingPID, holderPID)
	require.Equal(t, []string{"org-row-nowait", "receipt-nowait"}, trace.snapshot())

	// NOWAIT probes by the actual blocker rule out reversed receipt/row ordering.
	// Roll them back before testing the recovery deadline; only the receipt is held.
	require.NoError(t, owner.SavePoint("check_order").Error)
	var rowID uuid.UUID
	require.NoError(t, owner.Raw("SELECT id FROM organizations WHERE id=? FOR UPDATE NOWAIT", f.organization.ID).Row().Scan(&rowID))
	require.Equal(t, f.organization.ID, rowID)
	require.NoError(t, owner.Raw("SELECT id FROM messages WHERE organization_id=? AND id=? FOR UPDATE NOWAIT", f.organization.ID, claim.ID).Row().Scan(&rowID))
	require.Equal(t, claim.ID, rowID)
	require.NoError(t, owner.RollbackTo("check_order").Error)
	competing := models.Message{
		BaseModel: models.BaseModel{ID: uuid.New()}, OrganizationID: f.organization.ID, ContactID: f.contact.ID, WhatsAppAccount: f.selected.Name,
		WhatsAppMessageID: wamid, Direction: models.DirectionIncoming, MessageType: models.MessageTypeText,
		Content: "Synthetic independently committed owner", Status: models.MessageStatusReceived, Metadata: models.JSONB{},
	}
	if mode == "different_durable_owner" {
		require.NoError(t, owner.Create(&competing).Error)
	} else if mode == "settled_same_row" {
		change := owner.Model(&models.Message{}).Where("organization_id = ? AND id = ? AND status = ?", f.organization.ID, claim.ID, models.MessageStatusPending).Updates(map[string]any{"status": models.MessageStatusDelivered, "whats_app_message_id": wamid})
		require.NoError(t, change.Error)
		require.EqualValues(t, 1, change.RowsAffected)
	}
	if mode != "recovery_deadline" {
		require.NoError(t, owner.Commit().Error)
	}
	select {
	case <-done:
	case <-time.After(15 * time.Second):
		t.Fatal("recovery exceeded its bounded wait")
	}
	require.NoError(t, routeErr)
	if mode == "recovery_deadline" {
		require.NoError(t, owner.Rollback().Error)
	}
	wantStatus, wantWAMID := models.MessageStatusPending, ""
	if mode == "released" {
		wantStatus, wantWAMID = models.MessageStatusSent, wamid
	} else if mode == "settled_same_row" {
		wantStatus, wantWAMID = models.MessageStatusDelivered, wamid
	}
	errorEvents := []string{"org-row-nowait", "receipt-nowait"}
	if mode == "different_durable_owner" {
		errorEvents = append(errorEvents, "other-durable-owner")
	} else if mode == "recovery_deadline" {
		errorEvents = append(errorEvents, "receipt-wait-deadline")
	}
	require.Equal(t, errorEvents, trace.snapshot())

	checkReply := func(requestStatus int, responseBody []byte) {
		require.Equal(t, fasthttp.StatusOK, requestStatus)
		var response struct {
			Data struct {
				ID     uuid.UUID            `json:"id"`
				Status models.MessageStatus `json:"status"`
				WAMID  string               `json:"wamid"`
			} `json:"data"`
		}
		require.NoError(t, json.Unmarshal(responseBody, &response))
		require.Equal(t, claim.ID, response.Data.ID)
		require.Equal(t, wantStatus, response.Data.Status)
		require.Equal(t, wantWAMID, response.Data.WAMID)
	}
	checkReply(testutil.GetResponseStatusCode(request), testutil.GetResponseBody(request))
	if audience != nil {
		// Same FIFO as the real status/new-message broadcasts. Anything emitted
		// by this completed recovery is visible before our barrier, without a sleep.
		f.app.WSHub.BroadcastToOrg(f.organization.ID, appwebsocket.WSMessage{Type: "fixture_after_receipt_recovery"})
		require.Equal(t, "fixture_after_receipt_recovery", receiveLegacyReplyWSEnvelope(t, audience.SendChan()).Type, "the winner owns its notifications")
	}

	replay := legacyReplyRequestWithKey(t, f, body, key)
	require.NoError(t, f.app.SendLegacyWhatsAppConversationReply(replay))
	checkReply(testutil.GetResponseStatusCode(replay), testutil.GetResponseBody(replay))
	final := pending()
	require.Equal(t, claim.ID, final.ID)
	require.Equal(t, wantStatus, final.Status)
	require.Equal(t, wantWAMID, final.WhatsAppMessageID)
	require.Empty(t, final.ErrorMessage)
	var owners []models.Message
	require.NoError(t, db.Unscoped().Where("organization_id=? AND btrim(whats_app_message_id)=?", f.organization.ID, wamid).Find(&owners).Error)
	switch mode {
	case "released", "settled_same_row":
		require.Len(t, owners, 1)
		require.Equal(t, claim.ID, owners[0].ID)
	case "different_durable_owner":
		require.Len(t, owners, 1)
		require.Equal(t, competing.ID, owners[0].ID)
		require.Equal(t, models.MessageStatusReceived, owners[0].Status)
	case "recovery_deadline":
		require.Empty(t, owners)
	}
	require.Equal(t, 1, f.mock.sentMessageCount(), "database recovery and idempotent replay must share a single provider attempt")
}
