package metarelay

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	channelapi "github.com/shridarpatil/whatomate/internal/channel"
	"github.com/shridarpatil/whatomate/internal/metaregistry"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/stretchr/testify/require"
)

type warmRegistryProbe struct {
	cached   *AccountConfig
	current  *AccountConfig
	err      error
	cacheUse []bool
}

func (resolver *warmRegistryProbe) Resolve(
	_ context.Context,
	_ models.Channel,
	_ string,
	_ string,
	useCache bool,
) (*AccountConfig, error) {
	resolver.cacheUse = append(resolver.cacheUse, useCache)
	if useCache && resolver.cached != nil {
		copy := *resolver.cached
		return &copy, nil
	}
	if resolver.err != nil {
		return nil, resolver.err
	}
	copy := *resolver.current
	return &copy, nil
}

func TestSignedBodyVerification(t *testing.T) {
	body := []byte(`{"event":"one"}`)
	signature := signBody("secret-one", body)
	if !verifySignedBody("secret-one", signature, body) {
		t.Fatal("valid signature was rejected")
	}
	uppercaseDigest := signaturePrefix + strings.ToUpper(strings.TrimPrefix(signature, signaturePrefix))
	if !verifySignedBody("secret-one", uppercaseDigest, body) {
		t.Fatal("equivalent uppercase hexadecimal digest was rejected")
	}
	if verifySignedBody("secret-two", signature, body) {
		t.Fatal("cross-secret signature was accepted")
	}
	if verifySignedBody("secret-one", signature, []byte(`{"event":"two"}`)) {
		t.Fatal("tampered body was accepted")
	}
	for _, malformed := range []string{
		"",
		"SHA256=abc",
		"sha256=not-hex",
		"sha256=00",
		signature + "00",
	} {
		if verifySignedBody("secret-one", malformed, body) {
			t.Fatalf("malformed signature %q was accepted", malformed)
		}
	}
}

func TestWebhookRoutesRejectCrossAppCredentials(t *testing.T) {
	config := newTestConfig(t)
	store := newMemoryServerStore()
	server, err := NewServer(config, store)
	if err != nil {
		t.Fatalf("new server: %v", err)
	}
	handler := server.Handler()

	assertVerificationStatus := func(path, token string, want int) {
		t.Helper()
		request := httptest.NewRequest(
			http.MethodGet,
			path+"?hub.mode=subscribe&hub.challenge=challenge&hub.verify_token="+token,
			nil,
		)
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, request)
		if response.Code != want {
			t.Fatalf("%s with token %q: got %d, want %d", path, token, response.Code, want)
		}
	}

	assertVerificationStatus(
		"/v1/meta/messenger/webhook",
		config.MessengerVerifyToken,
		http.StatusOK,
	)
	assertVerificationStatus(
		"/v1/meta/messenger/webhook",
		config.InstagramLoginVerifyToken,
		http.StatusForbidden,
	)
	assertVerificationStatus(
		"/v1/meta/instagram/webhook",
		config.InstagramLoginVerifyToken,
		http.StatusOK,
	)
	assertVerificationStatus(
		"/v1/meta/instagram/webhook",
		config.MessengerVerifyToken,
		http.StatusForbidden,
	)

	pageBody := []byte(`{"object":"page","entry":[{"id":"page-1","time":1770000000,"messaging":[]}]}`)
	instagramBody := []byte(`{"object":"instagram","entry":[{"id":"ig-direct-1","time":1770000000,"messaging":[]}]}`)
	assertWebhookStatus := func(path, secret string, body []byte, want int) {
		t.Helper()
		request := httptest.NewRequest(http.MethodPost, path, bytes.NewReader(body))
		request.Header.Set(MetaSignatureHeader, signBody(secret, body))
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, request)
		if response.Code != want {
			t.Fatalf("%s: got %d (%s), want %d", path, response.Code, response.Body.String(), want)
		}
	}

	assertWebhookStatus(
		"/v1/meta/messenger/webhook",
		config.InstagramLoginAppSecret,
		pageBody,
		http.StatusUnauthorized,
	)
	assertWebhookStatus(
		"/v1/meta/instagram/webhook",
		config.MessengerAppSecret,
		instagramBody,
		http.StatusUnauthorized,
	)
	assertWebhookStatus(
		"/v1/meta/messenger/webhook",
		config.MessengerAppSecret,
		pageBody,
		http.StatusOK,
	)
	assertWebhookStatus(
		"/v1/meta/instagram/webhook",
		config.InstagramLoginAppSecret,
		instagramBody,
		http.StatusOK,
	)

	// Even a correctly signed delivery cannot cross app/account bindings.
	assertWebhookStatus(
		"/v1/meta/messenger/webhook",
		config.MessengerAppSecret,
		instagramBody,
		http.StatusNotFound,
	)
	assertWebhookStatus(
		"/v1/meta/instagram/webhook",
		config.InstagramLoginAppSecret,
		pageBody,
		http.StatusNotFound,
	)

	oldRoute := httptest.NewRequest(http.MethodPost, "/v1/meta/webhook", bytes.NewReader(pageBody))
	oldRoute.Header.Set(MetaSignatureHeader, signBody(config.MessengerAppSecret, pageBody))
	oldResponse := httptest.NewRecorder()
	handler.ServeHTTP(oldResponse, oldRoute)
	if oldResponse.Code != http.StatusNotFound {
		t.Fatalf("legacy shared webhook route returned %d, want 404", oldResponse.Code)
	}
	if store.acceptCalls != 2 {
		t.Fatalf("durable accept called %d times, want 2", store.acceptCalls)
	}
}

func TestManagedMessengerWebhookUsesDistinctDynamicCredentialsAndKeepsStaticRouteCompatible(t *testing.T) {
	config := newTestConfig(t)
	config.RegistryEnabled = true
	config.RegistryURL = "https://app.example.test/internal/meta-registry/v1/resolve"
	config.RegistrySecret = "registry-service-secret-at-least-32-bytes"
	config.RegistryEdgeSecret = "registry-edge-secret-at-least-32-bytes"
	config.ManagedMessengerAppID = "123456"
	config.ManagedMessengerAppSecret = "managed-messenger-app-secret-at-least-32-bytes"
	config.ManagedMessengerVerifyToken = "managed-messenger-verify-token"
	static, _ := config.accountByKey("messenger-page")
	dynamic := *static
	dynamic.Key = "managed-page"
	dynamic.ExternalAccountID = "managed-page-1"
	dynamic.PlatformAppID = config.ManagedMessengerAppID
	dynamic.registryManaged = true
	store := newMemoryServerStore()
	server, err := NewServer(config, store)
	if err != nil {
		t.Fatalf("new server: %v", err)
	}
	server.registry = fixedRegistryResolver{account: &dynamic}
	handler := server.Handler()

	assertVerification := func(path, token string, want int) {
		t.Helper()
		request := httptest.NewRequest(http.MethodGet,
			path+"?hub.mode=subscribe&hub.challenge=challenge&hub.verify_token="+token, nil)
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, request)
		if response.Code != want {
			t.Fatalf("%s verification returned %d (%s), want %d", path, response.Code, response.Body.String(), want)
		}
	}
	assertVerification("/v1/meta/messenger/managed-webhook", config.ManagedMessengerVerifyToken, http.StatusOK)
	assertVerification("/v1/meta/messenger/managed-webhook", config.MessengerVerifyToken, http.StatusForbidden)
	assertVerification("/v1/meta/messenger/webhook", config.ManagedMessengerVerifyToken, http.StatusForbidden)

	managedBody := []byte(`{"object":"page","entry":[{"id":"managed-page-1","time":1770000000,"messaging":[]}]}`)
	staticBody := []byte(`{"object":"page","entry":[{"id":"page-1","time":1770000000,"messaging":[]}]}`)
	assertWebhook := func(path, secret string, body []byte, want int) {
		t.Helper()
		request := httptest.NewRequest(http.MethodPost, path, bytes.NewReader(body))
		request.Header.Set(MetaSignatureHeader, signBody(secret, body))
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, request)
		if response.Code != want {
			t.Fatalf("%s returned %d (%s), want %d", path, response.Code, response.Body.String(), want)
		}
	}
	assertWebhook("/v1/meta/messenger/managed-webhook", config.MessengerAppSecret, managedBody, http.StatusUnauthorized)
	assertWebhook("/v1/meta/messenger/webhook", config.ManagedMessengerAppSecret, staticBody, http.StatusUnauthorized)
	assertWebhook("/v1/meta/messenger/managed-webhook", config.ManagedMessengerAppSecret, staticBody, http.StatusNotFound)
	assertWebhook("/v1/meta/messenger/managed-webhook", config.ManagedMessengerAppSecret, managedBody, http.StatusOK)
	assertWebhook("/v1/meta/messenger/webhook", config.MessengerAppSecret, staticBody, http.StatusOK)
	if store.acceptCalls != 2 {
		t.Fatalf("durable accept called %d times, want managed+legacy only", store.acceptCalls)
	}
}

// The database-side health and approval transitions are covered by
// TestMetaRegistryPendingBindingIsHealthOnlyUntilExplicitApproval and
// TestManagedMessengerActivationRequiresFreshHealthAndCredentialFences.
// Exercise their two registry responses through the managed relay here.
func TestManagedMessengerInboundPendingThenApprovedTextRetry(t *testing.T) {
	config := newTestConfig(t)
	config.RegistryEnabled = true
	config.RegistryQueueReader = InboundJobSchemaVersion
	config.RegistryURL = "https://app.example.test" + metaregistry.ResolvePath
	config.RegistrySecret = registryClientTestSecret
	config.RegistryEdgeSecret = "synthetic-registry-edge-secret-at-least-32-bytes"
	config.RegistryCacheTTL = 10 * time.Second
	config.RegistryTimeout = time.Second
	config.ManagedMessengerAppID = "123456"
	config.ManagedMessengerAppSecret = "synthetic-managed-messenger-secret-for-tests"
	config.ManagedMessengerVerifyToken = "synthetic-managed-messenger-verification"

	now := time.Date(2026, 8, 15, 2, 0, 0, 0, time.UTC)
	binding := metaregistry.Binding{
		SchemaVersion: metaregistry.SchemaVersion, LeaseID: uuid.New(), LeaseExpiresAt: now.Add(30 * time.Second),
		OrganizationID: uuid.New(), ChannelAccountID: uuid.New(),
		Channel: models.ChannelMessenger, ExternalAccountID: "200", PlatformAppID: config.ManagedMessengerAppID,
		ReReplyWebhookURL: "https://app.example.test/api/webhooks/channels/account",
		AccessToken:       "fixture-page", InboundSecret: "fixture-inbound", OutboundSecret: "fixture-outbound",
		CredentialID: uuid.New(), CredentialVersion: 4, WebhookCredentialID: uuid.New(), WebhookCredentialVersion: 7,
		OwnershipCheckedAt: now,
	}
	approved := false
	var purposes []string
	registryHTTP := &http.Client{Transport: roundTripFunc(func(request *http.Request) (*http.Response, error) {
		defer func() { _ = request.Body.Close() }()
		body, err := io.ReadAll(request.Body)
		if err != nil {
			return nil, err
		}
		nonce := request.Header.Get(metaregistry.NonceHeader)
		if err := metaregistry.VerifyRequest(config.RegistrySecret, request.Method, request.URL.Path,
			request.Header.Get(metaregistry.TimestampHeader), nonce, request.Header.Get(metaregistry.SignatureHeader), body, now); err != nil {
			return nil, err
		}
		var lookup metaregistry.ResolveRequest
		if err := json.Unmarshal(body, &lookup); err != nil {
			return nil, err
		}
		if request.URL.String() != config.RegistryURL || request.Method != http.MethodPost ||
			lookup.Channel != binding.Channel || lookup.ExternalAccountID != binding.ExternalAccountID {
			return nil, errors.New("unexpected managed Page lookup")
		}
		purposes = append(purposes, lookup.Purpose)
		status, payload := http.StatusConflict, []byte(`{"error":"binding_stale"}`)
		if approved {
			status = http.StatusOK
			payload, err = json.Marshal(binding)
			if err != nil {
				return nil, err
			}
		}
		response := httptest.NewRecorder()
		response.Header().Set(metaregistry.ResponseHeader, metaregistry.SignResponse(config.RegistrySecret, nonce, status, payload))
		response.WriteHeader(status)
		_, _ = response.Write(payload)
		return response.Result(), nil
	})}
	registry, err := NewRegistryClient(config, registryHTTP)
	require.NoError(t, err)
	registry.now = func() time.Time { return now }
	store := newMemoryServerStore()
	server, err := NewServer(config, store)
	require.NoError(t, err)
	server.registry = registry
	handler := server.Handler()

	raw := []byte(`{"object":"page","entry":[{"id":"200","time":1770000000,"messaging":[{
		"sender":{"id":"300"},"recipient":{"id":"200"},"timestamp":1770000000123,
		"message":{"mid":"mid-first","text":"First review message"}
	}]}]}`)
	deliver := func(t *testing.T, status int, body string) {
		t.Helper()
		req := httptest.NewRequest(http.MethodPost, "/v1/meta/messenger/managed-webhook", bytes.NewReader(raw))
		req.Header.Set(MetaSignatureHeader, signBody(config.ManagedMessengerAppSecret, raw))
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, req)
		require.Equal(t, status, response.Code)
		require.Equal(t, body, response.Body.String())
	}

	// A subscription and even a passing health check leave the Page pending.
	deliver(t, http.StatusServiceUnavailable, `{"error":"registry_binding_stale"}`)
	require.Zero(t, store.acceptCalls)
	require.Empty(t, store.accepted)
	require.Equal(t, []string{metaregistry.ResolvePurposeInbound}, purposes)

	// Model provider redelivery after approval, then an identical HTTP retry.
	// The acceptance-store boundary sees both calls but stores one job.
	approved = true
	for attempt := 1; attempt <= 2; attempt++ {
		deliver(t, http.StatusOK, "EVENT_RECEIVED")
		require.Equal(t, attempt, store.acceptCalls)
		require.Len(t, store.accepted, 1)
		require.Len(t, store.accepted[digestHex(raw)], 1)
	}
	job := store.accepted[digestHex(raw)][0]
	require.NotEmpty(t, job.ID)
	require.Equal(t, InboundJobSchemaVersion, job.SchemaVersion)
	require.Equal(t, "registry."+binding.ChannelAccountID.String(), job.AccountKey)
	require.Equal(t, binding.CredentialID.String()+":4:"+binding.WebhookCredentialID.String()+":7", job.RegistryFence)

	// Hand off exactly what the acceptance store retained. The worker must
	// resolve the current binding and forward one signed canonical text.
	queue := &fakeQueueStore{jobs: []InboundJob{job}}
	var forwarded [][]byte
	receiver := &http.Client{Transport: roundTripFunc(func(request *http.Request) (*http.Response, error) {
		defer func() { _ = request.Body.Close() }()
		body, err := io.ReadAll(request.Body)
		if err != nil {
			return nil, err
		}
		if request.Method != http.MethodPost || request.URL.String() != binding.ReReplyWebhookURL ||
			!verifySignedBody(binding.InboundSecret, request.Header.Get(channelapi.RelaySignatureHeader), body) {
			return nil, errors.New("unexpected relay delivery")
		}
		forwarded = append(forwarded, body)
		response := httptest.NewRecorder()
		response.WriteHeader(http.StatusOK)
		_, _ = response.WriteString(`{"data":{"accepted":true,"duplicate":false,"retry":false,"event_count":1}}`)
		return response.Result(), nil
	})}
	worker, err := NewWorker(config, queue, WithWorkerHTTPClient(receiver))
	require.NoError(t, err)
	worker.registry = registry
	require.NoError(t, worker.ProcessOnce(t.Context()))
	require.NoError(t, worker.ProcessOnce(t.Context()))
	require.Equal(t, []string{metaregistry.ResolvePurposeInbound, metaregistry.ResolvePurposeInbound, metaregistry.ResolvePurposeWorker}, purposes)
	require.Equal(t, []string{job.ID}, queue.completed)
	require.Empty(t, queue.retried)
	require.Empty(t, queue.parked)
	require.Empty(t, queue.dead)
	require.Len(t, forwarded, 1)
	require.Equal(t, job.Body, forwarded[0])

	adapter := channelapi.NewRelayAdapter(models.ChannelMessenger, nil, "")
	events, err := adapter.NormalizeWebhook(t.Context(), &models.ChannelAccount{ExternalAccountID: binding.ExternalAccountID}, forwarded[0])
	require.NoError(t, err)
	require.Len(t, events, 1)
	event := events[0]
	require.Equal(t, "meta:messenger:200:message:mid-first", event.DedupeKey)
	require.Equal(t, "mid-first", event.ProviderEventID)
	require.Equal(t, channelapi.NormalizedEventTypeMessage, event.Type)
	require.NotNil(t, event.Message)
	require.Equal(t, "mid-first", event.Message.ExternalMessageID)
	require.Equal(t, "300", event.Message.Sender.ExternalID)
	require.Equal(t, "300", event.Message.Conversation.ExternalID)
	require.Equal(t, models.DirectionIncoming, event.Message.Direction)
	require.Len(t, event.Message.Parts, 1)
	require.Equal(t, models.MessagePartTypeText, event.Message.Parts[0].Type)
	require.Equal(t, "First review message", event.Message.Parts[0].Text)

	// With the isolated test Redis, exercise the same webhook through the
	// durable store. Use a separate store client for the worker to rule out local state.
	if endpoint := os.Getenv("TEST_REDIS_URL"); endpoint != "" {
		t.Run("redis", func(t *testing.T) {
			config.RedisURL = endpoint
			config.RedisPrefix = "test:messenger:" + uuid.NewString() + ":"
			durable, err := NewRedisStore(config)
			require.NoError(t, err)
			t.Cleanup(func() { require.NoError(t, durable.Close()) })
			t.Cleanup(func() {
				ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
				defer cancel()
				keys := []string{durable.inboundJobKey(job.ID)}
				for _, suffix := range []string{"accepted:" + digestHex(raw), "completed:" + job.ID, "due", "processing", "attempts"} {
					keys = append(keys, config.RedisPrefix+"inbound:"+suffix)
				}
				_, err := durable.client.Del(ctx, keys...).Result()
				require.NoError(t, err)
			})
			real, err := NewServer(config, durable)
			require.NoError(t, err)
			handler = real.Handler()
			approved = false
			// Clear the previous approval's cached fixture by using a fresh client.
			fresh, err := NewRegistryClient(config, registryHTTP)
			require.NoError(t, err)
			fresh.now = func() time.Time { return now }
			real.registry = fresh
			deliver(t, http.StatusServiceUnavailable, `{"error":"registry_binding_stale"}`)
			acceptedKey := config.RedisPrefix + "inbound:accepted:" + digestHex(raw)
			require.Zero(t, durable.client.Exists(t.Context(), acceptedKey).Val())
			approved = true
			deliver(t, http.StatusOK, "EVENT_RECEIVED")
			deliver(t, http.StatusOK, "EVENT_RECEIVED")
			require.EqualValues(t, 1, durable.client.ZCard(t.Context(), config.RedisPrefix+"inbound:due").Val())
			require.EqualValues(t, 1, durable.client.Exists(t.Context(), acceptedKey).Val())
			queued, err := durable.client.Get(t.Context(), durable.inboundJobKey(job.ID)).Bytes()
			require.NoError(t, err)
			var stored InboundJob
			require.NoError(t, json.Unmarshal(queued, &stored))
			require.Equal(t, job.Body, stored.Body)
			require.Equal(t, job.RegistryFence, stored.RegistryFence)
			reopened, err := NewRedisStore(config)
			require.NoError(t, err)
			t.Cleanup(func() { require.NoError(t, reopened.Close()) })
			next, err := NewWorker(config, reopened, WithWorkerHTTPClient(receiver))
			require.NoError(t, err)
			next.registry = real.registry
			forwarded = nil
			require.NoError(t, next.ProcessOnce(t.Context()))
			deliver(t, http.StatusOK, "EVENT_RECEIVED")
			require.NoError(t, next.ProcessOnce(t.Context()))
			require.Equal(t, [][]byte{job.Body}, forwarded)
			require.Equal(t, "1", reopened.client.Get(t.Context(), config.RedisPrefix+"inbound:completed:"+job.ID).Val())
			require.Zero(t, reopened.client.Exists(t.Context(), durable.inboundJobKey(job.ID)).Val())
		})
	}
}

func TestManagedInstagramWebhookIsIsolatedAndStaticMappingKeepsPrecedence(t *testing.T) {
	config := newTestConfig(t)
	config.RegistryEnabled = true
	config.RegistryURL = "https://app.example.test/internal/meta-registry/v1/resolve"
	config.RegistrySecret = "registry-service-secret-at-least-32-bytes"
	config.RegistryEdgeSecret = "registry-edge-secret-at-least-32-bytes"
	config.ManagedInstagramAppID = "789012"
	config.ManagedInstagramAppSecret = "managed-instagram-app-secret-at-least-32-bytes"
	config.ManagedInstagramVerifyToken = "managed-instagram-verify-token"
	static, _ := config.accountByKey("instagram-direct")
	dynamic := *static
	dynamic.Key = "managed-instagram-profile"
	dynamic.ExternalAccountID = "managed-ig-1"
	dynamic.PlatformAppID = config.ManagedInstagramAppID
	dynamic.registryManaged = true
	store := newMemoryServerStore()
	server, err := NewServer(config, store)
	if err != nil {
		t.Fatalf("new server: %v", err)
	}
	server.registry = fixedRegistryResolver{account: &dynamic}
	handler := server.Handler()

	verify := func(path, token string, want int) {
		t.Helper()
		request := httptest.NewRequest(
			http.MethodGet,
			path+"?hub.mode=subscribe&hub.challenge=challenge&hub.verify_token="+token,
			nil,
		)
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, request)
		if response.Code != want {
			t.Fatalf("%s verification returned %d, want %d", path, response.Code, want)
		}
	}
	verify("/v1/meta/instagram/managed-webhook", config.ManagedInstagramVerifyToken, http.StatusOK)
	verify("/v1/meta/instagram/managed-webhook", config.InstagramLoginVerifyToken, http.StatusForbidden)
	verify("/v1/meta/instagram/webhook", config.ManagedInstagramVerifyToken, http.StatusForbidden)

	managedBody := []byte(`{"object":"instagram","entry":[{"id":"managed-ig-1","time":1770000000,"messaging":[{"sender":{"id":"customer-1"},"recipient":{"id":"managed-ig-1"},"timestamp":1770000000000,"message":{"mid":"managed-mid","text":"hello"}}]}]}`)
	staticBody := []byte(`{"object":"instagram","entry":[{"id":"ig-direct-1","time":1770000000,"messaging":[{"sender":{"id":"customer-2"},"recipient":{"id":"ig-direct-1"},"timestamp":1770000000000,"message":{"mid":"static-mid","text":"hello"}}]}]}`)
	post := func(path, secret string, body []byte, want int) {
		t.Helper()
		request := httptest.NewRequest(http.MethodPost, path, bytes.NewReader(body))
		request.Header.Set(MetaSignatureHeader, signBody(secret, body))
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, request)
		if response.Code != want {
			t.Fatalf("%s returned %d (%s), want %d", path, response.Code, response.Body.String(), want)
		}
	}
	post("/v1/meta/instagram/managed-webhook", config.InstagramLoginAppSecret, managedBody, http.StatusUnauthorized)
	post("/v1/meta/instagram/webhook", config.ManagedInstagramAppSecret, staticBody, http.StatusUnauthorized)
	post("/v1/meta/instagram/managed-webhook", config.ManagedInstagramAppSecret, staticBody, http.StatusNotFound)
	post("/v1/meta/instagram/managed-webhook", config.ManagedInstagramAppSecret, managedBody, http.StatusOK)
	post("/v1/meta/instagram/webhook", config.InstagramLoginAppSecret, staticBody, http.StatusOK)
	if store.acceptCalls != 2 {
		t.Fatalf("durable accept called %d times, want managed+static only", store.acceptCalls)
	}
}

func TestManagedInstagramInboundBypassesWarmRegistryLeaseAfterDowngrade(t *testing.T) {
	config := newTestConfig(t)
	config.RegistryEnabled = true
	config.RegistryURL = "https://app.example.test/internal/meta-registry/v1/resolve"
	config.RegistrySecret = "registry-service-secret-at-least-32-bytes"
	config.RegistryEdgeSecret = "registry-edge-secret-at-least-32-bytes"
	config.ManagedInstagramAppID = "789012"
	config.ManagedInstagramAppSecret = "managed-instagram-app-secret-at-least-32-bytes"
	config.ManagedInstagramVerifyToken = "managed-instagram-verify-token"
	static, _ := config.accountByKey("instagram-direct")
	dynamic := *static
	dynamic.Key = "managed-instagram-cache-probe"
	dynamic.ExternalAccountID = "managed-ig-cache-probe"
	dynamic.PlatformAppID = config.ManagedInstagramAppID
	dynamic.registryManaged = true
	resolver := &warmRegistryProbe{
		cached: &dynamic,
		err:    ErrRegistryStale,
	}
	store := newMemoryServerStore()
	server, err := NewServer(config, store)
	if err != nil {
		t.Fatalf("new server: %v", err)
	}
	server.registry = resolver
	body := []byte(`{"object":"instagram","entry":[{"id":"managed-ig-cache-probe","time":1770000000,"messaging":[]}]}`)
	request := httptest.NewRequest(
		http.MethodPost, "/v1/meta/instagram/managed-webhook", bytes.NewReader(body),
	)
	request.Header.Set(MetaSignatureHeader, signBody(config.ManagedInstagramAppSecret, body))
	response := httptest.NewRecorder()
	server.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusServiceUnavailable {
		t.Fatalf("managed webhook returned %d (%s), want 503", response.Code, response.Body.String())
	}
	if len(resolver.cacheUse) != 1 || resolver.cacheUse[0] {
		t.Fatalf("managed Instagram inbound used cached registry lease: %#v", resolver.cacheUse)
	}
	if store.acceptCalls != 0 {
		t.Fatalf("durable accept called %d times after downgrade, want zero", store.acceptCalls)
	}
}

func TestWebhookAcceptanceIsIdempotent(t *testing.T) {
	config := newTestConfig(t)
	store := newMemoryServerStore()
	server, err := NewServer(config, store)
	if err != nil {
		t.Fatalf("new server: %v", err)
	}
	body := []byte(`{
	  "object":"page",
	  "entry":[{
	    "id":"page-1",
	    "time":1770000000,
	    "messaging":[{
	      "sender":{"id":"customer-1"},
	      "recipient":{"id":"page-1"},
	      "timestamp":1770000000123,
	      "message":{"mid":"mid-1","text":"hello"}
	    }]
	  }]
	}`)
	for attempt := 0; attempt < 2; attempt++ {
		request := httptest.NewRequest(
			http.MethodPost,
			"/v1/meta/messenger/webhook",
			bytes.NewReader(body),
		)
		request.Header.Set(MetaSignatureHeader, signBody(config.MessengerAppSecret, body))
		response := httptest.NewRecorder()
		server.Handler().ServeHTTP(response, request)
		if response.Code != http.StatusOK {
			t.Fatalf("attempt %d: got %d (%s)", attempt, response.Code, response.Body.String())
		}
	}
	if len(store.accepted) != 1 || store.acceptCalls != 2 {
		t.Fatalf("accepted=%d calls=%d, want one durable acceptance across two calls", len(store.accepted), store.acceptCalls)
	}
}

func TestWebhookAcknowledgesOnlyAfterAllSplitJobsAreDurablyAccepted(t *testing.T) {
	config := newTestConfig(t)
	store := newMemoryServerStore()
	server, err := NewServer(config, store)
	if err != nil {
		t.Fatalf("new server: %v", err)
	}

	raw := testMetaTextWebhookBody(t, 6000, "hello")
	if len(raw) > int(defaultInboundBodyLimit) {
		t.Fatalf(
			"test raw body is %d bytes and exceeds the webhook limit %d",
			len(raw),
			defaultInboundBodyLimit,
		)
	}
	request := httptest.NewRequest(
		http.MethodPost,
		"/v1/meta/messenger/webhook",
		bytes.NewReader(raw),
	)
	request.Header.Set(MetaSignatureHeader, signBody(config.MessengerAppSecret, raw))
	response := httptest.NewRecorder()
	server.Handler().ServeHTTP(response, request)

	if response.Code != http.StatusOK {
		t.Fatalf("got %d (%s), want acknowledged webhook", response.Code, response.Body.String())
	}
	jobs := store.accepted[digestHex(raw)]
	if store.acceptCalls != 1 || len(jobs) <= 1 {
		t.Fatalf(
			"durable acceptance calls=%d jobs=%d, want one atomic multi-job acceptance",
			store.acceptCalls,
			len(jobs),
		)
	}
	for index, job := range jobs {
		if len(job.Body) > channelapi.RelayCanonicalWebhookMaxBodyBytes {
			t.Fatalf(
				"accepted job %d has %d bytes, canonical maximum is %d",
				index,
				len(job.Body),
				channelapi.RelayCanonicalWebhookMaxBodyBytes,
			)
		}
	}
}
