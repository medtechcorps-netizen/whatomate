package handlers

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/shridarpatil/whatomate/pkg/whatsapp"
	"github.com/stretchr/testify/require"
	"gorm.io/gorm"
)

func TestH1MediaFetchRealContinuationAllowsCommittedIntake(t *testing.T) {
	for _, route := range []string{"classic", "coexistence"} {
		t.Run(route, func(t *testing.T) {
			app, shared, _, account := h1IngressFixture(t, route == "coexistence")
			require.NoError(t, shared.Model(&account).Update("api_version", "v21.0").Error)
			require.NoError(t, shared.Create(&models.ChatbotSettings{
				OrganizationID: account.OrganizationID, WhatsAppAccount: account.Name,
				IsEnabled: true, SessionTimeoutMins: 30,
			}).Error)
			fetching, resume := make(chan struct{}), make(chan struct{})
			var once sync.Once
			releaseFetch := func() { once.Do(func() { close(resume) }) }
			provider := &coexistenceMediaServer{token: account.AccessToken}
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if strings.HasPrefix(r.URL.Path, "/cdn/") {
					close(fetching)
					select {
					case <-resume:
					case <-r.Context().Done():
						return
					}
				}
				provider.handler(w, r)
			}))
			defer server.Close()
			app.WhatsApp = whatsapp.NewWithBaseURL(app.Log, server.URL)
			provider.baseURL = server.URL
			app.Config.Storage.Type = "s3"
			store := newBlockingCoexistenceMediaStore()
			app.ObjectStore = store
			phone := coexistenceAdmissionTestPhone()
			var photo IncomingTextMessage
			require.NoError(t, json.Unmarshal([]byte(fmt.Sprintf(
				`{"id":%q,"from":%q,"type":"image","image":{"id":"test-photo","mime_type":"image/jpeg"}}`,
				"wamid.h1.media-"+uuid.NewString(), phone)), &photo))
			persist := func(message IncomingTextMessage) *persistedIncomingMessage {
				t.Helper()
				work, duplicate, err := app.persistAuthenticatedIncomingMessageBeforeAck(account.PhoneID, message, "Synthetic", strings.Repeat("b", 64))
				require.NoError(t, err)
				require.False(t, duplicate)
				require.NotNil(t, work)
				return work
			}
			work := persist(photo)
			ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
			defer cancel()
			done := make(chan error, 1)
			joined := make(chan struct{})
			go func() {
				defer close(joined)
				done <- NewInboundContinuationProcessor(app, time.Second).ProcessMessage(ctx, account.OrganizationID, work.Persisted.ID)
			}()
			defer func() {
				releaseFetch()
				store.release()
				cancel()
				select {
				case <-joined:
				case <-time.After(10 * time.Second):
					t.Error("media continuation did not finish")
				}
			}()
			select {
			case <-fetching:
			case err := <-done:
				t.Fatalf("continuation never reached the provider GET: %v", err)
			case <-ctx.Done():
				t.Fatal("media continuation did not reach its GET")
			}
			next := persist(inboundContinuationTextMessage(t, "wamid.h1.text-"+uuid.NewString(), phone, "next message"))
			require.NotNil(t, next.Persisted.InboxConversationID)
			require.Equal(t, models.ScheduledJobStatusPending,
				loadInboundContinuationJob(t, &App{DB: shared}, account.OrganizationID, next.Persisted.ID).Status)
			releaseFetch()
			select {
			case <-store.putStarted:
			case <-ctx.Done():
				t.Fatal("attachment did not reach storage")
			}
			store.release()
			select {
			case err := <-done:
				require.NoError(t, err)
			case <-ctx.Done():
				t.Fatal("media continuation did not finish after storage")
			}
			var saved models.Message
			require.NoError(t, shared.Where("organization_id = ? AND id = ?", account.OrganizationID, work.Persisted.ID).First(&saved).Error)
			require.True(t, isTenantObjectKey(account.OrganizationID, saved.MediaURL))
			require.EqualValues(t, 1, provider.metadataCalls.Load())
			require.EqualValues(t, 1, provider.downloadCalls.Load())
			h1OrgEmpty(t, &app.continuationAdmission)
		})
	}
}

func TestH1IntakeCohort_WriterEndsAtCommitWhileMirrorKeepsCredit(t *testing.T) {
	for _, route := range []string{"classic", "coexistence"} {
		t.Run(route, func(t *testing.T) {
			app, shared, _, account := h1IngressFixture(t, route == "coexistence")
			phone := coexistenceAdmissionTestPhone()
			newMessage := func(text string) IncomingTextMessage {
				return inboundContinuationTextMessage(t, "wamid.h1-overlap-"+uuid.NewString(), phone, text)
			}
			type result struct {
				work      *persistedIncomingMessage
				duplicate bool
				err       error
			}
			persist := func(m IncomingTextMessage) (r result) {
				if route == "classic" {
					r.work, r.duplicate, r.err = app.persistIncomingMessageBeforeAck(account.PhoneID, m, "Synthetic")
				} else {
					r.work, r.duplicate, r.err = app.persistAuthenticatedIncomingMessageBeforeAck(account.PhoneID, m, "Synthetic", strings.Repeat("a", 64))
				}
				return
			}
			replay := newMessage("already stored")
			seed := persist(replay)
			require.NoError(t, seed.err)
			require.NotNil(t, seed.work)
			if route == "classic" {
				removed := shared.Where("organization_id = ? AND id = ?", account.OrganizationID, seed.work.Persisted.ID).Delete(&models.Message{})
				require.NoError(t, removed.Error)
				require.EqualValues(t, 1, removed.RowsAffected)
			} else {
				h1RecoveryOnlyFixtureOrganization(t, &h1CapacityLegacyFixture{app: app, works: []*persistedIncomingMessage{seed.work}})
			}
			first, third := newMessage("first projection"), newMessage("third projection")
			load := func(wamid string) (models.Message, error) {
				var m models.Message
				err := shared.Where("organization_id = ? AND whats_app_message_id = ?", account.OrganizationID, wamid).First(&m).Error
				return m, err
			}
			started, resume := make(chan struct{}), make(chan struct{})
			var entered atomic.Bool
			var once sync.Once
			releaseMirror := func() { once.Do(func() { close(resume) }) }
			callback := "h1:committed-mirror:" + uuid.NewString()
			require.NoError(t, app.DB.Callback().Row().Before("gorm:row").Register(callback, func(tx *gorm.DB) {
				// The mirror verifies the legacy account before locking its
				// projection. Pause here so the next intake can use PostgreSQL.
				if entered.Load() || tx.Statement.Table != "whatsapp_accounts" || len(tx.Statement.Selects) != 1 ||
					tx.Statement.Selects[0] != "id, organization_id, name, status, phone_id, business_id" {
					return
				}
				if _, err := load(first.ID); err == nil && entered.CompareAndSwap(false, true) {
					close(started)
					<-resume
				}
			}))
			var jobs sync.WaitGroup
			background := func(f func()) { jobs.Add(1); go func() { defer jobs.Done(); f() }() }
			start := func(m IncomingTextMessage) <-chan result {
				done := make(chan result, 1)
				background(func() { done <- persist(m) })
				return done
			}
			wait := func(done <-chan result) result {
				t.Helper()
				select {
				case r := <-done:
					return r
				case <-time.After(10 * time.Second):
					t.Fatal("intake did not return")
					return result{}
				}
			}
			ctx, cancel := context.WithCancel(context.Background())
			t.Cleanup(func() {
				cancel()
				releaseMirror()
				jobs.Wait()
				_ = app.DB.Callback().Row().Remove(callback)
			})
			firstResult := start(first)
			select {
			case <-started:
			case r := <-firstResult:
				t.Fatalf("missing committed mirror: %v", r.err)
			case <-time.After(10 * time.Second):
				t.Fatal("mirror did not start")
			}
			storedFirst, err := load(first.ID)
			require.NoError(t, err)
			require.Nil(t, storedFirst.InboxConversationID)
			before := loadInboundContinuationJob(t, &App{DB: shared}, account.OrganizationID, storedFirst.ID)
			processor := NewInboundContinuationProcessor(app, time.Second)
			recovery := make(chan error, 1)
			background(func() {
				if route == "classic" {
					recovery <- processor.ProcessMessage(ctx, account.OrganizationID, storedFirst.ID)
				} else {
					recovery <- processor.RunOnce(ctx)
				}
			})
			g := &app.continuationAdmission
			h1CapacityWaitQueue(t, g, 1, 1)
			noOp := wait(start(replay))
			require.NoError(t, noOp.err)
			require.True(t, noOp.duplicate)
			require.Nil(t, noOp.work)
			thirdResult := start(third)
			require.Eventually(t, func() bool { m, err := load(third.ID); return err == nil && m.InboxConversationID == nil }, 5*time.Second, time.Millisecond,
				"following intake must commit while the first mirror is paused")
			h1CapacityWaitQueue(t, g, 2, 1)
			require.Equal(t, before, loadInboundContinuationJob(t, &App{DB: shared}, account.OrganizationID, storedFirst.ID))
			cancel()
			select {
			case err := <-recovery:
				require.ErrorIs(t, err, context.Canceled)
			case <-time.After(5 * time.Second):
				t.Fatal("queued recovery did not cancel")
			}
			releaseMirror()
			for _, done := range []<-chan result{firstResult, thirdResult} {
				r := wait(done)
				require.NoError(t, r.err)
				require.NotNil(t, r.work)
				require.False(t, r.duplicate)
			}
			storedFirst, err = load(first.ID)
			require.NoError(t, err)
			storedThird, err := load(third.ID)
			require.NoError(t, err)
			require.NotNil(t, storedFirst.InboxConversationID)
			require.Equal(t, storedFirst.InboxConversationID, storedThird.InboxConversationID)
			var conversation models.InboxConversation
			require.NoError(t, shared.First(&conversation, "id = ?", *storedFirst.InboxConversationID).Error)
			require.Equal(t, "third projection", conversation.LastMessagePreview)
			require.NotNil(t, conversation.LastMessageAt)
			require.True(t, conversation.LastMessageAt.Equal(storedThird.EffectiveIngestedAt()))
			h1OrgEmpty(t, g)
		})
	}
}

func TestH1IntakeCohort_RealIngressUsesIntakeAfterDiscoveryAndKeepsPreparationOrdinary(t *testing.T) {
	for _, route := range []string{"classic", "coexistence"} {
		t.Run(route, func(t *testing.T) {
			app, shared, pool, account := h1IngressFixture(t, route == "coexistence")
			g := &app.continuationAdmission
			before := h1IngressCounts(t, shared, account.OrganizationID)
			hold := h1OrgHold(t, g, 1, inboundContinuationPerformPriority, func() int { return 10 }, account.OrganizationID.String(), inboundContinuationWriter)
			processor := NewInboundContinuationProcessor(app, time.Second)
			ctx, cancelPreparation := context.WithCancel(context.Background())
			preparation, preparationJoined := make(chan h1CapacityAdmissionResult, 1), make(chan struct{})
			type result struct {
				work      *persistedIncomingMessage
				duplicate bool
				err       error
			}
			done, joined := make(chan result, 1), make(chan struct{})
			started := false
			t.Cleanup(func() {
				cancelPreparation()
				hold()
				select {
				case <-preparationJoined:
				case <-time.After(5 * time.Second):
					t.Error("ordinary preparation admission did not join")
				}
				// Release a granted but unconsumed preparation before joining the
				// ingress worker; failure-path cleanup must not retain its permit.
				select {
				case pending := <-preparation:
					if pending.release != nil {
						pending.release()
					}
				default:
				}
				if started {
					select {
					case <-joined:
					case <-time.After(30 * time.Second):
						t.Error("real intake admission did not join")
					}
				}
				h1IngressJoin(t, app)
			})
			go func() {
				defer close(preparationJoined)
				permit, _, err := processor.acquirePreparationCapacity(ctx, account.OrganizationID, inboundContinuationReader)
				release, err := inboundContinuationRelease(permit, err)
				preparation <- h1CapacityAdmissionResult{release: release, err: err}
			}()
			h1CapacityWaitQueue(t, g, 1, 1)
			message := inboundContinuationTextMessage(t, "wamid.intake-routing-"+uuid.NewString(), coexistenceAdmissionTestPhone(), "Synthetic intake route")
			persist := func() result {
				var r result
				if route == "coexistence" {
					r.work, r.duplicate, r.err = app.persistAuthenticatedIncomingMessageBeforeAck(account.PhoneID, message, "Synthetic intake", strings.Repeat("a", 64))
				} else {
					r.work, r.duplicate, r.err = app.persistIncomingMessageBeforeAck(account.PhoneID, message, "Synthetic intake")
				}
				return r
			}
			started = true
			go func() { defer close(joined); done <- persist() }()
			require.Eventually(t, func() bool {
				g.mu.Lock()
				defer g.mu.Unlock()
				if g.used != 1 || len(g.waiters) != 2 || pool.Stats().InUse != 0 {
					return false
				}
				ordinary, intake := g.waiters[0], g.waiters[1]
				return !ordinary.intake && intake.intake &&
					ordinary.organization == account.OrganizationID.String() && intake.organization == account.OrganizationID.String() &&
					ordinary.mode == inboundContinuationReader && intake.mode == inboundContinuationWriter &&
					ordinary.priority == inboundContinuationFreshPriority && intake.priority == inboundContinuationFreshPriority
			}, 5*time.Second, time.Millisecond, "actual discovery must release SQL/credit, then queue only ingress as intake")
			require.Equal(t, before, h1IngressCounts(t, shared, account.OrganizationID))
			hold()
			select {
			case got := <-done:
				require.NoError(t, got.err)
				require.NotNil(t, got.work)
				require.Equal(t, account.OrganizationID, got.work.OrganizationID)
				require.False(t, got.duplicate)
			case <-time.After(10 * time.Second):
				t.Fatal("captured real intake did not precede the older preparation")
			}
			p := h1OrgGrant(t, preparation)
			p()
			h1IngressJoin(t, app)
			after := h1IngressCounts(t, shared, account.OrganizationID)
			require.Equal(t, before["messages"]+1, after["messages"])
			require.Equal(t, before["jobs"]+1, after["jobs"])
			replayed := persist()
			require.NoError(t, replayed.err)
			require.True(t, replayed.duplicate)
			h1IngressJoin(t, app)
			require.Equal(t, after, h1IngressCounts(t, shared, account.OrganizationID))
			h1OrgEmpty(t, g)
		})
	}
}
