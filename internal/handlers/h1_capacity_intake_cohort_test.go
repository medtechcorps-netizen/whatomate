package handlers

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/shridarpatil/whatomate/internal/config"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/shridarpatil/whatomate/pkg/whatsapp"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/require"
)

func TestH1MediaFetchGrantsOneIntakeBeforeStorage(t *testing.T) {
	for _, outcome := range []string{"stored", "cancel-drain"} {
		t.Run(outcome, func(t *testing.T) {
			organization := uuid.New()
			provider := &coexistenceMediaServer{token: "synthetic"}
			fetching, resume := make(chan struct{}), make(chan struct{})
			var once sync.Once
			releaseFetch := func() { once.Do(func() { close(resume) }) }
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
			defer releaseFetch()
			provider.baseURL = server.URL
			store := newBlockingCoexistenceMediaStore()
			defer store.release()
			app := &App{Config: &config.Config{}, Log: testutil.NopLogger(), ObjectStore: store}
			app.Config.Storage.Type = "s3"
			app.WhatsApp = whatsapp.NewWithBaseURL(app.Log, server.URL)
			account := &models.WhatsAppAccount{OrganizationID: organization, AccessToken: provider.token, APIVersion: "v21.0"}
			var incoming IncomingTextMessage
			require.NoError(t, json.Unmarshal([]byte(`{"type":"image","image":{"id":"attachment","mime_type":"image/jpeg"}}`), &incoming))
			extracted := app.extractMessageContentForPersistence(incoming)
			gate := &app.continuationAdmission
			maximum := func() int { return 20 }
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			writer, err := gate.acquireScopedClass(ctx, nil, 1, inboundContinuationPerformPriority, maximum,
				organization.String(), inboundContinuationWriter, false)
			require.NoError(t, err)
			defer writer.release()
			done := make(chan error, 1)
			go func() { done <- app.hydrateExtractedIncomingMedia(ctx, incoming, account, &extracted, writer) }()
			select {
			case <-fetching:
			case err := <-done:
				t.Fatalf("missing attachment GET: %v", err)
			case <-time.After(3 * time.Second):
				t.Fatal("attachment GET did not start")
			}
			otherMedia := h1OrgAcquireAsync(t, gate, ctx, nil, 1, inboundContinuationPerformPriority,
				maximum, organization.String(), inboundContinuationWriter)
			reader := h1OrgAcquireAsync(t, gate, ctx, nil, 1, inboundContinuationPerformPriority,
				maximum, organization.String(), inboundContinuationReader)
			h1CapacityWaitQueue(t, gate, 1, 2)
			wait, stop := context.WithTimeout(ctx, time.Second)
			intake, err := gate.acquireIntake(wait, nil, maximum, organization.String())
			stop()
			require.NoError(t, err, "intake must progress during the read-only provider fetch")
			defer intake.release()
			otherWorkspace, err := gate.acquireScoped(ctx, nil, 1, inboundContinuationPerformPriority,
				maximum, uuid.NewString(), inboundContinuationWriter)
			require.NoError(t, err)
			h1CapacityWaitQueue(t, gate, 3, 2)
			otherWorkspace()
			late := h1IntakeAsync(t, gate, ctx, nil, maximum, organization.String())
			h1CapacityWaitQueue(t, gate, 2, 3)
			// Even a replay retains its borrowed writer until return. Its
			// post-commit hook must never detach the media writer's ownership.
			intake.finishIntakeWrite(outcome == "stored")
			if outcome == "cancel-drain" {
				cancel()
			}
			releaseFetch()
			if outcome == "stored" {
				require.Eventually(t, func() bool {
					gate.mu.Lock()
					defer gate.mu.Unlock()
					return gate.phases[organization.String()].mediaFetchState == mediaFetchDraining
				}, 2*time.Second, time.Millisecond, "the GET must finish while intake still owns its turn")
				select {
				case <-store.putStarted:
					t.Fatal("storage started before the borrowed intake finished")
				case <-done:
					t.Fatal("transfer ended before the borrowed intake finished")
				default:
				}
				intake.release()
				select {
				case <-store.putStarted:
				case <-time.After(3 * time.Second):
					t.Fatal("storage did not resume after draining intake")
				}
				h1OrgBlocked(t, otherMedia)
				h1OrgBlocked(t, reader)
				h1OrgBlocked(t, late)
				store.release()
			}
			select {
			case err := <-done:
				if outcome == "stored" {
					require.NoError(t, err)
					require.True(t, isTenantObjectKey(organization, extracted.Media.MediaURL))
					require.EqualValues(t, 1, provider.downloadCalls.Load())
				} else {
					require.ErrorIs(t, err, context.Canceled)
					require.ErrorIs(t, err, errIncomingMediaWriter)
					require.Empty(t, extracted.Media.MediaURL)
					select {
					case <-store.putStarted:
						t.Fatal("canceled drain must stop before creating an object")
					default:
					}
				}
			case <-time.After(3 * time.Second):
				t.Fatal("transfer did not finish")
			}
			cancel()
			intake.release()
			writer.release()
			h1OrgEmpty(t, gate)
		})
	}
}

func TestH1MediaFetchKeepsPermitIdentityAndPoolLimit(t *testing.T) {
	ctx := context.Background()
	maximum := func() int { return 4 }
	var gate inboundContinuationAdmission
	org := uuid.NewString()
	writer, err := gate.acquireScopedClass(ctx, nil, 1, inboundContinuationFreshPriority, maximum,
		org, inboundContinuationWriter, false)
	require.NoError(t, err)
	defer writer.release()
	forbidden := func() ([]byte, error) { t.Fatal("an ineligible writer reached the provider"); return nil, nil }
	_, err = writer.fetchMedia(ctx, uuid.NewString(), forbidden)
	require.ErrorIs(t, err, errIncomingMediaWriter)
	_, err = writer.fetchMedia(ctx, org, func() ([]byte, error) {
		_, nested := writer.fetchMedia(ctx, org, forbidden)
		require.ErrorIs(t, nested, errIncomingMediaWriter)
		wait, cancel := context.WithTimeout(ctx, 50*time.Millisecond)
		defer cancel()
		_, refused := gate.acquireIntake(wait, nil, maximum, org)
		require.ErrorIs(t, refused, context.DeadlineExceeded)
		return nil, nil
	})
	require.NoError(t, err)
	writer.release()
	_, err = writer.fetchMedia(ctx, org, forbidden)
	require.ErrorIs(t, err, errIncomingMediaWriter)
	intake, err := gate.acquireIntake(ctx, nil, maximum, org)
	require.NoError(t, err)
	defer intake.release()
	_, err = intake.fetchMedia(ctx, org, forbidden)
	require.ErrorIs(t, err, errIncomingMediaWriter)
}

// Intake and ordinary helpers share the same grant/ownership oracle. Queue
// inspection establishes ordering only; tests never change scheduler state.
func h1IntakeAsync(t *testing.T, g *inboundContinuationAdmission, ctx context.Context, stop <-chan struct{}, maximum func() int, organization string) <-chan h1CapacityAdmissionResult {
	t.Helper()
	ctx, cancel := context.WithCancel(ctx)
	joined := make(chan struct{})
	done := make(chan h1CapacityAdmissionResult, 1)
	go func() {
		defer close(joined)
		release, err := inboundContinuationRelease(g.acquireIntake(ctx, stop, maximum, organization))
		done <- h1CapacityAdmissionResult{release: release, err: err}
	}()
	t.Cleanup(func() {
		cancel()
		select {
		case <-joined:
		case <-time.After(5 * time.Second):
			t.Error("intake admission waiter did not join")
		}
		select {
		case got := <-done:
			if got.release != nil {
				got.release()
			}
		default:
		}
	})
	return done
}

func h1IntakeNormal(t *testing.T, g *inboundContinuationAdmission, maximum func() int, mode int) <-chan h1CapacityAdmissionResult {
	t.Helper()
	return h1OrgAcquireAsync(t, g, context.Background(), nil, 1, inboundContinuationFreshPriority, maximum, "tenant", mode)
}

func TestH1IntakeCohort_SnapshotPrecedesPreparationWithoutSpendingQuota(t *testing.T) {
	var g inboundContinuationAdmission
	maximum := func() int { return 10 }
	anchor := h1OrgHold(t, &g, 1, inboundContinuationPerformPriority, maximum, "tenant", inboundContinuationReader)
	preparation := h1IntakeNormal(t, &g, maximum, inboundContinuationWriter)
	h1CapacityWaitQueue(t, &g, 1, 1)
	first := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 1, 2)
	second := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 1, 3)
	anchor()
	a := h1OrgGrant(t, first) // This actual normal grant seals both intake identities.
	h1CapacityWaitQueue(t, &g, 1, 2)
	h1OrgBlocked(t, preparation)
	late := []<-chan h1CapacityAdmissionResult{h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")}
	reader := h1IntakeNormal(t, &g, maximum, inboundContinuationReader)
	h1CapacityWaitQueue(t, &g, 1, 4)
	a()
	b := h1OrgGrant(t, second)
	h1OrgBlocked(t, preparation)
	h1OrgBlocked(t, late[0])
	b()
	current := h1OrgGrant(t, preparation)
	// Both normal classes stay queued. New ingress arrives during every
	// preparation grant but cannot extend the sealed writer-turn intake set.
	for ordinal := 2; ordinal <= 50; ordinal++ {
		late = append(late, h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant"))
		next := h1IntakeNormal(t, &g, maximum, inboundContinuationWriter)
		h1CapacityWaitQueue(t, &g, 1, len(late)+2)
		current()
		current = h1OrgGrant(t, next)
		h1OrgBlocked(t, reader)
		for _, waiting := range late {
			h1OrgBlocked(t, waiting)
		}
	}
	current()
	r := h1OrgGrant(t, reader)
	for _, waiting := range late {
		h1OrgBlocked(t, waiting)
	}
	r()
	// A later genuine writer turn serves the finite late set in queue order.
	for _, waiting := range late {
		release := h1OrgGrant(t, waiting)
		release()
	}
	h1OrgEmpty(t, &g)
}

func TestH1IntakeCohort_CancelRejoinLosesSnapshotMembership(t *testing.T) {
	var g inboundContinuationAdmission
	maximum := func() int { return 10 }
	anchor := h1OrgHold(t, &g, 1, inboundContinuationPerformPriority, maximum, "tenant", inboundContinuationReader)
	first := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 1, 1)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	oldAttempt := h1IntakeAsync(t, &g, ctx, nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 1, 2)
	anchor()
	a := h1OrgGrant(t, first)
	cancel()
	got := h1CapacityReceiveAdmission(t, oldAttempt)
	require.ErrorIs(t, got.err, context.Canceled)
	require.Nil(t, got.release)
	h1CapacityWaitQueue(t, &g, 1, 0)
	retry := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	preparation := h1IntakeNormal(t, &g, maximum, inboundContinuationWriter)
	reader := h1IntakeNormal(t, &g, maximum, inboundContinuationReader)
	h1CapacityWaitQueue(t, &g, 1, 3)
	a()
	p := h1OrgGrant(t, preparation)
	h1OrgBlocked(t, retry)
	p()
	r := h1OrgGrant(t, reader)
	h1OrgBlocked(t, retry)
	r()
	newAttempt := h1OrgGrant(t, retry)
	newAttempt()
	h1OrgEmpty(t, &g)
}

func TestH1IntakeCohort_NoReaderRenewalServesPreparationBeforeLateIntake(t *testing.T) {
	var g inboundContinuationAdmission
	maximum := func() int { return 10 }
	first := h1OrgGrant(t, h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant"))
	late := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	preparation := h1IntakeNormal(t, &g, maximum, inboundContinuationWriter)
	h1CapacityWaitQueue(t, &g, 1, 2)
	first()
	current := h1OrgGrant(t, preparation)
	for ordinal := 2; ordinal <= 50; ordinal++ {
		next := h1IntakeNormal(t, &g, maximum, inboundContinuationWriter)
		h1CapacityWaitQueue(t, &g, 1, 2)
		current()
		current = h1OrgGrant(t, next)
		h1OrgBlocked(t, late)
	}
	// There is still preparation to do. A genuine normal-turn renewal must
	// now serve the late intake instead of extending preparation indefinitely.
	nextPreparation := h1IntakeNormal(t, &g, maximum, inboundContinuationWriter)
	h1CapacityWaitQueue(t, &g, 1, 2)
	current()
	renewed := h1OrgGrant(t, late)
	h1OrgBlocked(t, nextPreparation)
	reader := h1IntakeNormal(t, &g, maximum, inboundContinuationReader)
	h1CapacityWaitQueue(t, &g, 1, 2)
	renewed()
	current = h1OrgGrant(t, nextPreparation)
	// Renewal, unlike an apply override, starts a fresh preparation quota.
	for ordinal := 2; ordinal <= 50; ordinal++ {
		next := h1IntakeNormal(t, &g, maximum, inboundContinuationWriter)
		h1CapacityWaitQueue(t, &g, 1, 2)
		current()
		current = h1OrgGrant(t, next)
		h1OrgBlocked(t, reader)
	}
	current()
	r := h1OrgGrant(t, reader)
	r()
	h1OrgEmpty(t, &g)
}

func TestH1IntakeCohort_ExhaustedSnapshotRenewsForIngressOnly(t *testing.T) {
	for _, scenario := range []string{"remaining-members-canceled", "members-served"} {
		t.Run(scenario, func(t *testing.T) {
			var g inboundContinuationAdmission
			maximum := func() int { return 10 }
			anchor := h1OrgHold(t, &g, 1, inboundContinuationPerformPriority, maximum, "tenant", inboundContinuationReader)
			first := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
			h1CapacityWaitQueue(t, &g, 1, 1)
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			second := h1IntakeAsync(t, &g, ctx, nil, maximum, "tenant")
			h1CapacityWaitQueue(t, &g, 1, 2)
			stop := make(chan struct{})
			third := h1IntakeAsync(t, &g, context.Background(), stop, maximum, "tenant")
			h1CapacityWaitQueue(t, &g, 1, 3)
			anchor()
			a := h1OrgGrant(t, first)
			late := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
			h1CapacityWaitQueue(t, &g, 1, 3)
			if scenario == "remaining-members-canceled" {
				cancel()
				close(stop)
				got := h1CapacityReceiveAdmission(t, second)
				require.ErrorIs(t, got.err, context.Canceled)
				require.Nil(t, got.release)
				got = h1CapacityReceiveAdmission(t, third)
				require.ErrorIs(t, got.err, errInboundContinuationAdmissionStopped)
				require.Nil(t, got.release)
				h1CapacityWaitQueue(t, &g, 1, 1)
				a()
			} else {
				a()
				b := h1OrgGrant(t, second)
				h1OrgBlocked(t, late)
				b()
				c := h1OrgGrant(t, third)
				h1OrgBlocked(t, late)
				c()
			}
			// Duplicate/disabled routes may never enqueue any reader. This is a
			// new normal turn, not permission to strand or revive old identities.
			d := h1OrgGrant(t, late)
			d()
			h1OrgEmpty(t, &g)
		})
	}
}

func TestH1IntakeCohort_ApplyOverridePreservesSnapshotAndPreparationCount(t *testing.T) {
	var g inboundContinuationAdmission
	maximum := func() int { return 10 }
	current := h1OrgHold(t, &g, 1, inboundContinuationFreshPriority, maximum, "tenant", inboundContinuationWriter)
	for ordinal := 2; ordinal <= 49; ordinal++ {
		next := h1IntakeNormal(t, &g, maximum, inboundContinuationWriter)
		h1CapacityWaitQueue(t, &g, 1, 1)
		current()
		current = h1OrgGrant(t, next)
	}
	first := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 1, 1)
	second := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 1, 2)
	current()
	a := h1OrgGrant(t, first)
	late := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	lastPreparation := h1IntakeNormal(t, &g, maximum, inboundContinuationWriter)
	apply := h1OrgAcquireAsync(t, &g, context.Background(), nil, 3, inboundContinuationApplyPriority, maximum, "tenant", inboundContinuationReader)
	reader := h1IntakeNormal(t, &g, maximum, inboundContinuationReader)
	h1CapacityWaitQueue(t, &g, 1, 5)
	a()
	accepted := h1OrgGrant(t, apply)
	h1CapacityWaitQueue(t, &g, 3, 4)
	h1OrgBlocked(t, second)
	h1OrgBlocked(t, late)
	h1OrgBlocked(t, lastPreparation)
	accepted()
	b := h1OrgGrant(t, second)
	h1OrgBlocked(t, late)
	b()
	p := h1OrgGrant(t, lastPreparation)
	h1OrgBlocked(t, reader)
	h1OrgBlocked(t, late)
	p()
	r := h1OrgGrant(t, reader)
	h1OrgBlocked(t, late)
	r()
	l := h1OrgGrant(t, late)
	l()
	h1OrgEmpty(t, &g)
}

func TestH1IntakeCohort_ApplyOnlyWriterDoesNotSealSnapshot(t *testing.T) {
	var g inboundContinuationAdmission
	maximum := func() int { return 10 }
	anchor := h1OrgHold(t, &g, 1, inboundContinuationPerformPriority, maximum, "tenant", inboundContinuationReader)
	first := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 1, 1)
	apply := h1OrgAcquireAsync(t, &g, context.Background(), nil, 3, inboundContinuationApplyPriority, maximum, "tenant", inboundContinuationWriter)
	h1CapacityWaitQueue(t, &g, 1, 2)
	reader := h1IntakeNormal(t, &g, maximum, inboundContinuationReader)
	h1CapacityWaitQueue(t, &g, 1, 3)
	anchor()
	accepted := h1OrgGrant(t, apply)
	second := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 3, 3)
	accepted()
	r := h1OrgGrant(t, reader)
	h1OrgBlocked(t, first)
	r()
	a := h1OrgGrant(t, first)
	late := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	nextReader := h1IntakeNormal(t, &g, maximum, inboundContinuationReader)
	h1CapacityWaitQueue(t, &g, 1, 3)
	a()
	b := h1OrgGrant(t, second) // It arrived during apply, before actual snapshot seal.
	h1OrgBlocked(t, late)
	b()
	next := h1OrgGrant(t, nextReader)
	h1OrgBlocked(t, late)
	next()
	c := h1OrgGrant(t, late)
	c()
	h1OrgEmpty(t, &g)
}

func TestH1IntakeCohort_PreservesOtherTenantFIFOAndBlockedCreditHeadroom(t *testing.T) {
	var g inboundContinuationAdmission
	maximum := func() int { return 5 }
	fill1 := h1OrgHold(t, &g, 1, inboundContinuationFreshPriority, maximum, "", inboundContinuationUnscoped)
	fill2 := h1OrgHold(t, &g, 1, inboundContinuationFreshPriority, maximum, "", inboundContinuationUnscoped)
	anchor := h1OrgHold(t, &g, 1, inboundContinuationPerformPriority, maximum, "tenant-a", inboundContinuationReader)
	olderB := h1OrgAcquireAsync(t, &g, context.Background(), nil, 1, inboundContinuationFreshPriority, maximum, "tenant-b", inboundContinuationWriter)
	h1CapacityWaitQueue(t, &g, 3, 1)
	intakeA := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant-a")
	h1CapacityWaitQueue(t, &g, 3, 2)
	anchor()
	b := h1OrgGrant(t, olderB)
	h1OrgBlocked(t, intakeA)
	b()
	a := h1OrgGrant(t, intakeA)
	lateA := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant-a")
	h1CapacityWaitQueue(t, &g, 3, 1)
	readerB := h1OrgAcquireAsync(t, &g, context.Background(), nil, 1, inboundContinuationPerformPriority, maximum, "tenant-b", inboundContinuationReader)
	h1CapacityWaitQueue(t, &g, 3, 2)
	fill1()
	r := h1OrgGrant(t, readerB)
	h1CapacityWaitQueue(t, &g, 3, 1)
	h1OrgBlocked(t, lateA)
	r()
	a()
	late := h1OrgGrant(t, lateA)
	late()
	fill2()
	h1OrgEmpty(t, &g)
}

func TestH1IntakeCohort_UnsealedIntakeAtPreparationLimitPrecedesReader(t *testing.T) {
	var g inboundContinuationAdmission
	maximum := func() int { return 10 }
	current := h1OrgHold(t, &g, 1, inboundContinuationFreshPriority, maximum, "tenant", inboundContinuationWriter)
	for ordinal := 2; ordinal <= 50; ordinal++ {
		next := h1IntakeNormal(t, &g, maximum, inboundContinuationWriter)
		h1CapacityWaitQueue(t, &g, 1, 1)
		current()
		current = h1OrgGrant(t, next)
	}
	reader := h1IntakeNormal(t, &g, maximum, inboundContinuationReader)
	h1CapacityWaitQueue(t, &g, 1, 1)
	first := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 1, 2)
	current()
	intake := h1OrgGrant(t, first)
	h1OrgBlocked(t, reader)
	late := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 1, 2)
	intake()
	r := h1OrgGrant(t, reader)
	h1OrgBlocked(t, late)
	r()
	l := h1OrgGrant(t, late)
	l()
	h1OrgEmpty(t, &g)
}

func TestH1IntakeCohort_InvalidIntakeFailsBeforeOwnership(t *testing.T) {
	for _, tc := range []struct {
		name         string
		weight       int
		priority     int
		organization string
		mode         int
	}{
		{"empty-organization", 1, inboundContinuationFreshPriority, "", inboundContinuationWriter},
		{"weight-three", 3, inboundContinuationFreshPriority, "tenant", inboundContinuationWriter},
		{"perform-priority", 1, inboundContinuationPerformPriority, "tenant", inboundContinuationWriter},
		{"apply-priority", 1, inboundContinuationApplyPriority, "tenant", inboundContinuationWriter},
		{"reader-mode", 1, inboundContinuationFreshPriority, "tenant", inboundContinuationReader},
		{"unscoped-mode", 1, inboundContinuationFreshPriority, "", inboundContinuationUnscoped},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var g inboundContinuationAdmission
			var release *inboundContinuationPermit
			var err error
			maximum := func() int { return 10 }
			if tc.name == "empty-organization" {
				release, err = g.acquireIntake(context.Background(), nil, maximum, "")
			} else {
				release, err = g.acquireScopedClass(context.Background(), nil, tc.weight, tc.priority, maximum, tc.organization, tc.mode, true)
			}
			if release != nil {
				t.Cleanup(release.release)
			}
			require.Error(t, err)
			require.Nil(t, release)
			h1OrgEmpty(t, &g)
		})
	}
}

func TestH1IntakeCohort_CommittedCallbacksStayOrderedAndCharged(t *testing.T) {
	var g inboundContinuationAdmission
	maximum := func() int { return 20 }
	take := func(org string) *inboundContinuationPermit {
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		defer cancel()
		permit, err := g.acquireIntake(ctx, nil, maximum, org)
		require.NoError(t, err)
		t.Cleanup(permit.release)
		return permit
	}
	first := take("tenant")
	first.finishIntakeWrite(true)
	recovery := h1OrgAcquireAsync(t, &g, context.Background(), nil, 1, inboundContinuationFreshPriority, maximum, "tenant", inboundContinuationReader)
	h1CapacityWaitQueue(t, &g, 1, 1)
	replay := take("tenant")
	replay.finishIntakeWrite(false)
	// A no-op retains its credit for any post-commit reload but cannot
	// retain the writer or clear the earlier callback's turn.
	second := take("tenant")
	replay.release()
	started, admitted := make(chan struct{}), make(chan struct{})
	go func() {
		close(started)
		second.finishIntakeWrite(true)
		close(admitted)
	}()
	<-started
	third := h1IntakeAsync(t, &g, context.Background(), nil, maximum, "tenant")
	h1CapacityWaitQueue(t, &g, 2, 2)
	select {
	case <-admitted:
		t.Fatal("a later callback overtook its predecessor")
	default:
	}
	other := take("another tenant")
	other.finishIntakeWrite(true)
	other.release()
	first.release()
	first.release()
	select {
	case <-admitted:
	case <-time.After(time.Second):
		t.Fatal("later callback did not start after its predecessor returned")
	}
	// The overlapping writer drains its own projection before any ordinary
	// work, so continuous intake cannot indefinitely bypass recovery.
	h1CapacityWaitQueue(t, &g, 1, 2)
	second.release()
	h1OrgGrant(t, recovery)()
	thirdRelease := h1OrgGrant(t, third)
	// Rollback discards the commit hook. The final release is sufficient.
	thirdRelease()
	h1OrgEmpty(t, &g)
	g.mu.Lock()
	defer g.mu.Unlock()
	require.Empty(t, g.intakeCallbacks)
}
