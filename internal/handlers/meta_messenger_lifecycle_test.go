package handlers

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"testing/iotest"
	"time"

	"github.com/google/uuid"
	"github.com/redis/go-redis/v9"
	configpkg "github.com/shridarpatil/whatomate/internal/config"
	appcrypto "github.com/shridarpatil/whatomate/internal/crypto"
	"github.com/shridarpatil/whatomate/internal/metaregistry"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"github.com/valyala/fasthttp"
	"github.com/zerodha/fastglue"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

const (
	metaLifecycleTestAppID         = "100000000000001"
	metaLifecycleTestConfigID      = "300000000000001"
	metaLifecycleTestAppSecret     = "server-only-meta-lifecycle-test-secret-at-least-32-bytes"
	metaLifecycleTestBusinessID    = "200000000000001"
	metaLifecycleTestPageID        = "700000000000001"
	metaLifecycleTestUserID        = "900000000000001"
	metaLifecycleTestEncryptionKey = "meta-lifecycle-test-encryption-key-long-enough"
)

type metaMessengerRoundTripFunc func(*http.Request) (*http.Response, error)

func (fn metaMessengerRoundTripFunc) RoundTrip(request *http.Request) (*http.Response, error) {
	return fn(request)
}

var metaMessengerLifecycleEndpointHandlers = []struct {
	name    string
	handler func(*App, *fastglue.Request) error
}{
	{"status", (*App).GetMetaMessengerOnboardingStatus},
	{"start", (*App).StartMetaMessengerOnboarding},
	{"callback", (*App).ExchangeMetaMessengerOnboarding},
	{"select", (*App).SelectMetaMessengerOnboarding},
	{"reconnect", (*App).ReconnectMetaMessengerOnboarding},
	{"reconcile", (*App).ReconcileMetaMessengerSubscription},
	{"approve", (*App).ApproveMetaMessengerActivation},
	{"disconnect", (*App).DisconnectMetaMessenger},
}

func newMetaLifecycleGraphApp(t *testing.T, server *httptest.Server) *App {
	t.Helper()
	return &App{
		Config: &configpkg.Config{
			App:          configpkg.AppConfig{Environment: "test", EncryptionKey: metaLifecycleTestEncryptionKey},
			MetaRegistry: configpkg.MetaRegistryConfig{Enabled: true},
			MetaMessenger: configpkg.MetaMessengerConfig{
				Enabled: true, AppID: metaLifecycleTestAppID, ConfigID: metaLifecycleTestConfigID,
				AppSecret: metaLifecycleTestAppSecret, GraphAPIVersion: "v25.0",
				GraphBaseURL: "https://graph.meta.test", ReReplyBaseURL: "https://app.example.test",
				RelayBaseURL: "https://relay.example.test", AllowDevelopmentUserToken: true,
			},
		},
		HTTPClient: testutil.NewHTTPSRewriteClient(t, map[string]*httptest.Server{
			"https://graph.meta.test": server,
		}),
	}
}

func newMetaLifecycleAuthorizationFixture(
	t *testing.T,
) (*App, *models.Organization, *models.Organization, *models.User) {
	t.Helper()
	db := testutil.SetupTestDB(t)
	app := &App{
		DB: db, Log: testutil.NopLogger(),
		Config: &configpkg.Config{App: configpkg.AppConfig{Environment: "test"}},
	}
	home := testutil.CreateTestOrganization(t, db)
	target := testutil.CreateTestOrganization(t, db)
	homeRole := testutil.CreateTestRoleWithKeys(
		t, db, home.ID, "meta-messenger-home", []string{
			models.ResourceChannelAccounts + ":" + models.ActionWrite,
			models.ResourceSettingsIntegrations + ":" + models.ActionWrite,
		},
	)
	user := testutil.CreateTestUser(t, db, home.ID, testutil.WithRoleID(&homeRole.ID))
	targetRole := testutil.CreateTestRoleWithKeys(
		t, db, target.ID, "meta-messenger-target", []string{
			models.ResourceChannelAccounts + ":" + models.ActionWrite,
			models.ResourceSettingsIntegrations + ":" + models.ActionWrite,
		},
	)
	require.NoError(t, db.Create(&models.UserOrganization{
		BaseModel: models.BaseModel{ID: uuid.New()}, UserID: user.ID,
		OrganizationID: target.ID, RoleID: &targetRole.ID,
	}).Error)
	enableBookingCommerceTestEntitlement(t, db, home.ID, user.ID, "omnichannel.enabled")
	enableBookingCommerceTestEntitlement(t, db, target.ID, user.ID, "omnichannel.enabled")
	app.Config.MetaMessenger.AllowedOrganizationIDs = home.ID.String() + "," + target.ID.String()
	return app, home, target, user
}

func TestMetaMessengerLifecycleEndpointsRejectDefaultOrganizationFallback(t *testing.T) {
	app, home, _, user := newMetaLifecycleAuthorizationFixture(t)
	for _, endpoint := range metaMessengerLifecycleEndpointHandlers {
		for _, header := range []struct{ name, value string }{
			{name: "missing"},
			{name: "malformed", value: "not-a-workspace"},
		} {
			t.Run(endpoint.name+"_"+header.name, func(t *testing.T) {
				request := testutil.NewJSONRequest(t, map[string]any{})
				testutil.SetAuthContext(request, home.ID, user.ID)
				if header.value != "" {
					testutil.SetHeader(request, "X-Organization-ID", header.value)
				}
				require.NoError(t, endpoint.handler(app, request))
				testutil.AssertErrorResponse(
					t, request, fasthttp.StatusBadRequest,
					"X-Organization-ID must identify the selected organization",
				)
			})
		}
	}
}

func TestMetaMessengerLifecycleEndpointsRejectUnauthorizedAndDeletedOrganizations(t *testing.T) {
	app, home, target, user := newMetaLifecycleAuthorizationFixture(t)
	unauthorized := testutil.CreateTestOrganization(t, app.DB)
	require.NoError(t, app.DB.Delete(target).Error)

	for _, endpoint := range metaMessengerLifecycleEndpointHandlers {
		for _, targetOrganization := range []struct {
			name string
			id   uuid.UUID
		}{
			{name: "unauthorized", id: unauthorized.ID},
			{name: "deleted", id: target.ID},
		} {
			t.Run(endpoint.name+"_"+targetOrganization.name, func(t *testing.T) {
				request := testutil.NewJSONRequest(t, map[string]any{})
				testutil.SetAuthContext(request, home.ID, user.ID)
				testutil.SetHeader(request, "X-Organization-ID", targetOrganization.id.String())
				require.NoError(t, endpoint.handler(app, request))
				testutil.AssertErrorResponse(t, request, fasthttp.StatusForbidden, "not available")
			})
		}
	}
}

func TestMetaMessengerMutationRequiresIntegrationWriteBeforeRedisOrMeta(t *testing.T) {
	app, home, _, _ := newMetaLifecycleAuthorizationFixture(t)
	role := testutil.CreateTestRoleWithKeys(
		t,
		app.DB,
		home.ID,
		"meta-messenger-channel-only",
		[]string{
			models.ResourceChannelAccounts + ":" + models.ActionWrite,
			models.ResourceChannelAccounts + ":" + models.ActionDelete,
		},
	)
	user := testutil.CreateTestUser(t, app.DB, home.ID, testutil.WithRoleID(&role.ID))
	app.Redis = nil
	var providerCalls atomic.Int32
	app.HTTPClient = &http.Client{Transport: metaMessengerRoundTripFunc(func(*http.Request) (*http.Response, error) {
		providerCalls.Add(1)
		return nil, errors.New("unexpected Meta request")
	})}

	for _, endpoint := range metaMessengerLifecycleEndpointHandlers {
		if endpoint.name == "status" {
			continue
		}
		t.Run(endpoint.name, func(t *testing.T) {
			request := testutil.NewJSONRequest(t, map[string]any{})
			testutil.SetAuthContext(request, home.ID, user.ID)
			testutil.SetHeader(request, "X-Organization-ID", home.ID.String())
			require.NoError(t, endpoint.handler(app, request))
			testutil.AssertErrorResponse(t, request, fasthttp.StatusForbidden, "Insufficient permissions")
		})
	}
	assert.Zero(t, providerCalls.Load())
}

func TestMetaMessengerReconciliationRequiresBothWriteAndDeleteBeforeProvider(t *testing.T) {
	app, home, _, _ := newMetaLifecycleAuthorizationFixture(t)
	var providerCalls atomic.Int32
	app.Redis = nil
	app.HTTPClient = &http.Client{Transport: metaMessengerRoundTripFunc(func(*http.Request) (*http.Response, error) {
		providerCalls.Add(1)
		return nil, errors.New("unexpected Meta request")
	})}
	for _, testCase := range []struct {
		name        string
		permissions []string
	}{
		{
			name: "delete_only_fenced_subscribe",
			permissions: []string{
				models.ResourceChannelAccounts + ":" + models.ActionDelete,
				models.ResourceSettingsIntegrations + ":" + models.ActionWrite,
			},
		},
		{
			name: "write_only_fenced_unsubscribe",
			permissions: []string{
				models.ResourceChannelAccounts + ":" + models.ActionWrite,
				models.ResourceSettingsIntegrations + ":" + models.ActionWrite,
			},
		},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			role := testutil.CreateTestRoleWithKeys(t, app.DB, home.ID, testCase.name, testCase.permissions)
			user := testutil.CreateTestUser(t, app.DB, home.ID, testutil.WithRoleID(&role.ID))
			request := testutil.NewJSONRequest(t, map[string]any{})
			testutil.SetAuthContext(request, home.ID, user.ID)
			testutil.SetHeader(request, "X-Organization-ID", home.ID.String())
			require.NoError(t, app.ReconcileMetaMessengerSubscription(request))
			testutil.AssertErrorResponse(t, request, fasthttp.StatusForbidden, "Insufficient permissions")
		})
	}
	assert.Zero(t, providerCalls.Load())
}

func TestMetaMessengerStatusPinsSwitchedOrganizationAndRejectsUnavailableTargets(t *testing.T) {
	app, home, target, user := newMetaLifecycleAuthorizationFixture(t)

	request := testutil.NewGETRequest(t)
	testutil.SetAuthContext(request, home.ID, user.ID)
	testutil.SetHeader(request, "X-Organization-ID", target.ID.String())
	require.NoError(t, app.GetMetaMessengerOnboardingStatus(request))
	require.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(request))
	var response struct {
		Data struct {
			OrganizationID uuid.UUID `json:"organization_id"`
			Enabled        bool      `json:"enabled"`
		} `json:"data"`
	}
	require.NoError(t, json.Unmarshal(testutil.GetResponseBody(request), &response))
	assert.Equal(t, target.ID, response.Data.OrganizationID)
	assert.False(t, response.Data.Enabled)

	nonPilot := testutil.CreateTestOrganization(t, app.DB)
	nonPilotRole := testutil.CreateTestRoleWithKeys(
		t, app.DB, nonPilot.ID, "meta-messenger-non-pilot",
		[]string{
			models.ResourceChannelAccounts + ":" + models.ActionWrite,
			models.ResourceSettingsIntegrations + ":" + models.ActionWrite,
		},
	)
	require.NoError(t, app.DB.Create(&models.UserOrganization{
		BaseModel: models.BaseModel{ID: uuid.New()}, UserID: user.ID,
		OrganizationID: nonPilot.ID, RoleID: &nonPilotRole.ID,
	}).Error)
	enableBookingCommerceTestEntitlement(t, app.DB, nonPilot.ID, user.ID, "omnichannel.enabled")
	for _, endpoint := range []struct {
		name    string
		handler func(*App, *fastglue.Request) error
	}{
		{name: "status", handler: (*App).GetMetaMessengerOnboardingStatus},
		{name: "start", handler: (*App).StartMetaMessengerOnboarding},
	} {
		t.Run("non_pilot_"+endpoint.name, func(t *testing.T) {
			nonPilotRequest := testutil.NewJSONRequest(t, map[string]any{})
			testutil.SetAuthContext(nonPilotRequest, home.ID, user.ID)
			testutil.SetHeader(nonPilotRequest, "X-Organization-ID", nonPilot.ID.String())
			require.NoError(t, endpoint.handler(app, nonPilotRequest))
			testutil.AssertErrorResponse(t, nonPilotRequest, fasthttp.StatusNotFound, "not available for this workspace")
		})
	}

	unauthorized := testutil.CreateTestOrganization(t, app.DB)
	request = testutil.NewGETRequest(t)
	testutil.SetAuthContext(request, home.ID, user.ID)
	testutil.SetHeader(request, "X-Organization-ID", unauthorized.ID.String())
	require.NoError(t, app.GetMetaMessengerOnboardingStatus(request))
	testutil.AssertErrorResponse(t, request, fasthttp.StatusForbidden, "not available")

	require.NoError(t, app.DB.Delete(target).Error)
	request = testutil.NewGETRequest(t)
	testutil.SetAuthContext(request, home.ID, user.ID)
	testutil.SetHeader(request, "X-Organization-ID", target.ID.String())
	require.NoError(t, app.GetMetaMessengerOnboardingStatus(request))
	testutil.AssertErrorResponse(t, request, fasthttp.StatusForbidden, "not available")
}

func TestMetaMessengerStatusAllowsSuperAdminToPinExactActiveOrganization(t *testing.T) {
	db := testutil.SetupTestDB(t)
	app := &App{
		DB: db, Log: testutil.NopLogger(),
		Config: &configpkg.Config{App: configpkg.AppConfig{Environment: "test"}},
	}
	home := testutil.CreateTestOrganization(t, db)
	target := testutil.CreateTestOrganization(t, db)
	user := testutil.CreateTestUser(t, db, home.ID, testutil.WithSuperAdmin())
	enableBookingCommerceTestEntitlement(t, db, target.ID, user.ID, "omnichannel.enabled")
	app.Config.MetaMessenger.AllowedOrganizationIDs = target.ID.String()

	request := testutil.NewGETRequest(t)
	testutil.SetAuthContext(request, home.ID, user.ID)
	testutil.SetHeader(request, "X-Organization-ID", target.ID.String())
	require.NoError(t, app.GetMetaMessengerOnboardingStatus(request))
	require.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(request))
	var response struct {
		Data struct {
			OrganizationID uuid.UUID `json:"organization_id"`
		} `json:"data"`
	}
	require.NoError(t, json.Unmarshal(testutil.GetResponseBody(request), &response))
	assert.Equal(t, target.ID, response.Data.OrganizationID)
}

func TestMetaMessengerCodeExchangeKeepsFLfBCodeContractServerSide(t *testing.T) {
	var captured url.Values
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		assert.Equal(t, "/v25.0/oauth/access_token", request.URL.Path)
		assert.Equal(t, http.MethodPost, request.Method)
		assert.Empty(t, request.URL.RawQuery)
		require.NoError(t, request.ParseForm())
		captured = request.Form
		assert.NotContains(t, request.URL.String(), "authorization-code")
		assert.NotContains(t, request.URL.String(), metaLifecycleTestAppSecret)
		writer.Header().Set("Content-Type", "application/json")
		_, _ = writer.Write([]byte(`{"access_token":"user-token","token_type":"bearer","expires_in":3600}`))
	}))
	defer server.Close()
	app := newMetaLifecycleGraphApp(t, server)

	token, err := app.exchangeMetaMessengerAuthorizationCode(context.Background(), "authorization-code")
	require.NoError(t, err)
	assert.Equal(t, "user-token", token.AccessToken)
	assert.Equal(t, metaLifecycleTestAppID, captured.Get("client_id"))
	assert.Equal(t, metaLifecycleTestAppSecret, captured.Get("client_secret"))
	assert.Equal(t, "authorization-code", captured.Get("code"))
	assert.Empty(t, captured.Get("scope"))
	assert.Empty(t, captured.Get("redirect_uri"))
}

func TestMetaMessengerAuthenticatedGraphRequestsUseAppSecretProof(t *testing.T) {
	const accessToken = "server-only-provider-access-token"
	mac := hmac.New(sha256.New, []byte(metaLifecycleTestAppSecret))
	_, _ = mac.Write([]byte(accessToken))
	expectedProof := hex.EncodeToString(mac.Sum(nil))
	for _, method := range []string{http.MethodGet, http.MethodPost} {
		t.Run(method, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
				require.Equal(t, "Bearer "+accessToken, request.Header.Get("Authorization"))
				require.NoError(t, request.ParseForm())
				assert.Equal(t, expectedProof, request.Form.Get("appsecret_proof"))
				assert.NotContains(t, request.URL.String(), metaLifecycleTestAppSecret)
				assert.NotContains(t, request.Form.Encode(), metaLifecycleTestAppSecret)
				for name, values := range request.Header {
					assert.NotContains(t, name+strings.Join(values, ","), metaLifecycleTestAppSecret)
				}
				writer.Header().Set("Content-Type", "application/json")
				_, _ = writer.Write([]byte(`{"ok":true}`))
			}))
			defer server.Close()
			app := newMetaLifecycleGraphApp(t, server)
			var destination map[string]any
			err := app.doMetaMessengerGraphJSON(
				t.Context(), method, "me", url.Values{"fields": {"id"}},
				accessToken, &destination,
			)
			require.NoError(t, err)
			assert.Equal(t, true, destination["ok"])
		})
	}
}

func TestMetaMessengerTokenInspectionUsesExactScopesForGraphEdges(t *testing.T) {
	for _, testCase := range []struct {
		name          string
		tokenKind     string
		scopes        []string
		wantError     bool
		missingKey    string
		wantEdgeProof bool
	}{
		{
			name: "minimum plus business edge without read engagement",
			scopes: []string{
				"public_profile", "pages_show_list", "pages_manage_metadata",
				"pages_messaging", "business_management",
			},
		},
		{
			name: "public profile is required",
			scopes: []string{
				"pages_show_list", "pages_manage_metadata", "pages_messaging",
				"business_management",
			},
			wantError:  true,
			missingKey: "public_profile",
		},
		{
			name: "business management is required for business ownership edges",
			scopes: []string{
				"public_profile", "pages_show_list", "pages_manage_metadata",
				"pages_messaging",
			},
			wantError:  true,
			missingKey: "business_management",
		},
		{
			name:      "system user may defer only business management to exact edges",
			tokenKind: metaMessengerTokenKindSystemUser,
			scopes: []string{
				"public_profile", "pages_show_list", "pages_manage_metadata",
				"pages_messaging",
			},
			wantEdgeProof: true,
		},
		{
			name:      "system user still requires every Page scope",
			tokenKind: metaMessengerTokenKindSystemUser,
			scopes: []string{
				"public_profile", "pages_show_list", "pages_messaging",
			},
			wantError:  true,
			missingKey: "pages_manage_metadata",
		},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			tokenKind := testCase.tokenKind
			if tokenKind == "" {
				tokenKind = metaMessengerTokenKindUser
			}
			server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
				require.Equal(t, "/v25.0/debug_token", request.URL.Path)
				require.Equal(t, http.MethodGet, request.Method)
				appAccessToken := metaLifecycleTestAppID + "|" + metaLifecycleTestAppSecret
				assert.Equal(t, "Bearer "+appAccessToken, request.Header.Get("Authorization"))
				mac := hmac.New(sha256.New, []byte(metaLifecycleTestAppSecret))
				_, _ = mac.Write([]byte(appAccessToken))
				query := request.URL.Query()
				require.Len(t, query, 2)
				assert.Equal(t, "user-token", query.Get("input_token"))
				assert.Equal(t, hex.EncodeToString(mac.Sum(nil)), query.Get("appsecret_proof"))
				assert.Empty(t, query.Get("access_token"))
				assert.Equal(t, http.NoBody, request.Body)
				assert.NotContains(t, request.URL.String(), appAccessToken)
				assert.NotContains(t, request.URL.String(), metaLifecycleTestAppSecret)
				writer.Header().Set("Content-Type", "application/json")
				_ = json.NewEncoder(writer).Encode(map[string]any{"data": map[string]any{
					"is_valid": true,
					"app_id":   metaLifecycleTestAppID,
					"type":     tokenKind,
					"user_id":  metaLifecycleTestUserID,
					"scopes":   testCase.scopes,
				}})
			}))
			defer server.Close()

			inspection, err := newMetaLifecycleGraphApp(t, server).inspectMetaMessengerToken(
				context.Background(),
				"user-token",
				true,
			)
			if testCase.wantError {
				require.Error(t, err)
				assert.ErrorContains(t, err, testCase.missingKey)
				return
			}
			require.NoError(t, err)
			assert.ElementsMatch(t, testCase.scopes, inspection.Scopes)
			assert.Equal(t, testCase.wantEdgeProof, inspection.BusinessEdgeProofRequired)
			assert.NotContains(t, inspection.Scopes, "pages_read_engagement")
		})
	}
}

func TestMetaMessengerTokenInspectionRequiresBISUByDefault(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, _ *http.Request) {
		writer.Header().Set("Content-Type", "application/json")
		_, _ = writer.Write([]byte(`{"data":{"is_valid":true,"app_id":"100000000000001","type":"USER","user_id":"900000000000001","scopes":["public_profile","pages_show_list","pages_manage_metadata","pages_messaging","business_management"]}}`))
	}))
	defer server.Close()
	app := newMetaLifecycleGraphApp(t, server)
	app.Config.MetaMessenger.AllowDevelopmentUserToken = false

	_, err := app.inspectMetaMessengerToken(t.Context(), "user-token", true)
	require.Error(t, err)
	assert.ErrorContains(t, err, "Business Integration System User")
}

func TestMetaMessengerDiscoveryRequiresExactOwnedPageAndRequiredTasks(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		writer.Header().Set("Content-Type", "application/json")
		switch request.URL.Path {
		case "/v25.0/me":
			_, _ = writer.Write([]byte(`{"id":"900000000000001","name":"Admin"}`))
		case "/v25.0/me/accounts":
			_, _ = writer.Write([]byte(`{"data":[
				{"id":"700000000000001","name":"Owned","tasks":["PROFILE_PLUS_MESSAGING","MODERATE"],"access_token":"owned-token"},
				{"id":"700000000000002","name":"Client","tasks":["MESSAGING","MODERATE"],"access_token":"client-token"},
				{"id":"700000000000003","name":"No Messaging","tasks":["MODERATE"],"access_token":"limited-token"},
				{"id":"700000000000004","name":"No Moderation","tasks":["MESSAGING"],"access_token":"limited-token"}
			]}`))
		case "/v25.0/me/businesses":
			_, _ = writer.Write([]byte(`{"data":[{"id":"200000000000001","name":"Portfolio"}]}`))
		case "/v25.0/200000000000001/owned_pages":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001"},{"id":"700000000000003"},{"id":"700000000000004"}]}`))
		case "/v25.0/200000000000001/client_pages":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000002"}]}`))
		default:
			http.Error(writer, "unexpected", http.StatusNotFound)
		}
	}))
	defer server.Close()
	app := newMetaLifecycleGraphApp(t, server)
	platform, _, pages, err := app.discoverMetaMessengerInventory(context.Background(), "user-token", metaMessengerTokenInspection{
		AppID: metaLifecycleTestAppID, Type: metaMessengerTokenKindUser,
		UserID: metaLifecycleTestUserID, Scopes: append([]string(nil), metaMessengerRequiredScopes...),
		CheckedAt: time.Now().UTC(),
	})
	require.NoError(t, err)
	assert.Equal(t, metaLifecycleTestUserID, platform.UserID)
	byID := make(map[string]metaMessengerStoredPage)
	for _, page := range pages {
		byID[page.PageID] = page
	}
	assert.True(t, byID[metaLifecycleTestPageID].Selectable)
	plain, err := appcrypto.Decrypt(byID[metaLifecycleTestPageID].EncryptedPageToken, metaLifecycleTestEncryptionKey)
	require.NoError(t, err)
	assert.Equal(t, "owned-token", plain)
	assert.False(t, byID["700000000000002"].Selectable)
	assert.Equal(t, metaMessengerDisabledClient, byID["700000000000002"].DisabledReason)
	assert.False(t, byID["700000000000003"].Selectable)
	assert.Equal(t, metaMessengerDisabledTask, byID["700000000000003"].DisabledReason)
	assert.False(t, byID["700000000000004"].Selectable)
	assert.Equal(t, metaMessengerDisabledTask, byID["700000000000004"].DisabledReason)
}

func TestMetaMessengerRequiredPageTasksDoNotAcceptPartialAuthority(t *testing.T) {
	for _, testCase := range []struct {
		name  string
		tasks []string
		want  bool
	}{
		{"both exact tasks", []string{"MESSAGING", "MODERATE"}, true},
		{"profile plus messaging and moderation", []string{"PROFILE_PLUS_MESSAGING", "MODERATE"}, true},
		{"messaging only", []string{"MESSAGING"}, false},
		{"moderation only", []string{"MODERATE"}, false},
		{"manage is not an undocumented alias", []string{"MANAGE"}, false},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			assert.Equal(t, testCase.want, metaMessengerHasRequiredPageTasks(testCase.tasks))
		})
	}
}

func TestMetaMessengerSelectionRechecksBothPageTasksImmediatelyBeforePersistence(t *testing.T) {
	for _, testCase := range []struct {
		name      string
		tasks     []string
		wantValid bool
	}{
		{"both tasks remain", []string{"MESSAGING", "MODERATE"}, true},
		{"messaging was removed", []string{"MODERATE"}, false},
		{"moderation was removed", []string{"MESSAGING"}, false},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
				writer.Header().Set("Content-Type", "application/json")
				switch request.URL.Path {
				case "/v25.0/me/accounts":
					_ = json.NewEncoder(writer).Encode(map[string]any{"data": []map[string]any{{
						"id":           metaLifecycleTestPageID,
						"name":         "Owned Page",
						"tasks":        testCase.tasks,
						"access_token": "fresh-page-token",
					}}})
				case "/v25.0/200000000000001/owned_pages":
					_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Owned Page"}]}`))
				default:
					http.Error(writer, "unexpected", http.StatusNotFound)
				}
			}))
			defer server.Close()

			app := newMetaLifecycleGraphApp(t, server)
			inspection := metaMessengerTokenInspection{
				AppID: metaLifecycleTestAppID, Type: metaMessengerTokenKindUser,
				UserID: metaLifecycleTestUserID, Scopes: append([]string(nil), metaMessengerRequiredScopes...),
				CheckedAt: time.Now().UTC(),
			}
			selected := metaMessengerStoredPage{metaMessengerPageSummary: metaMessengerPageSummary{
				BusinessID: metaLifecycleTestBusinessID,
				PageID:     metaLifecycleTestPageID,
				Ownership:  metaMessengerOwnershipOwned,
				Selectable: true,
			}}
			fresh, err := app.revalidateMetaMessengerOwnedPage(
				context.Background(),
				uuid.Nil,
				"user-token",
				inspection,
				metaMessengerPlatformUser{
					UserID: metaLifecycleTestUserID, TokenKind: metaMessengerTokenKindUser,
				},
				selected,
			)
			if !testCase.wantValid {
				require.ErrorIs(t, err, errMetaMessengerSelectionInvalid)
				assert.Empty(t, fresh.EncryptedPageToken)
				return
			}
			require.NoError(t, err)
			assert.Equal(t, testCase.tasks, fresh.Tasks)
			plain, decryptErr := appcrypto.Decrypt(fresh.EncryptedPageToken, metaLifecycleTestEncryptionKey)
			require.NoError(t, decryptErr)
			assert.Equal(t, "fresh-page-token", plain)
		})
	}
}

func TestMetaMessengerSystemUserInventoryUsesAccountsPageToken(t *testing.T) {
	var paths []string
	var pathsMu sync.Mutex
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		writer.Header().Set("Content-Type", "application/json")
		pathsMu.Lock()
		paths = append(paths, request.URL.Path)
		pathsMu.Unlock()
		assert.Equal(t, "Bearer system-user-token", request.Header.Get("Authorization"))
		switch request.URL.Path {
		case "/v25.0/" + metaLifecycleTestUserID + "/assigned_pages":
			assert.Equal(t, "id,name,tasks", request.URL.Query().Get("fields"))
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Assigned Page","tasks":["MESSAGING","MODERATE"],"access_token":"unusable-assigned-token"}]}`))
		case "/v25.0/" + metaLifecycleTestUserID + "/accounts":
			assert.Equal(t, "id,name,tasks,access_token", request.URL.Query().Get("fields"))
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Account Page","tasks":["MESSAGING","MODERATE"],"access_token":"page-access-token"}]}`))
		case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Owned Page"}]}`))
		case "/v25.0/" + metaLifecycleTestBusinessID + "/client_pages":
			_, _ = writer.Write([]byte(`{"data":[]}`))
		default:
			http.Error(writer, "unexpected", http.StatusNotFound)
		}
	}))
	defer server.Close()

	app := newMetaLifecycleGraphApp(t, server)
	inspection := metaMessengerTokenInspection{
		AppID: metaLifecycleTestAppID, Type: metaMessengerTokenKindSystemUser,
		UserID:                    metaLifecycleTestUserID,
		Scopes:                    append([]string(nil), metaMessengerSystemUserRequiredScopes...),
		BusinessEdgeProofRequired: true,
		CheckedAt:                 time.Now().UTC(),
	}
	businesses, pages, err := app.discoverMetaMessengerSystemUserInventory(
		context.Background(),
		"system-user-token",
		inspection,
		metaMessengerPlatformUser{
			UserID: metaLifecycleTestUserID, TokenKind: metaMessengerTokenKindSystemUser,
			ClientBusinessID: metaLifecycleTestBusinessID,
		},
	)
	require.NoError(t, err)
	require.Len(t, businesses, 1)
	require.Len(t, pages, 1)
	assert.True(t, pages[0].Selectable)
	plain, decryptErr := appcrypto.Decrypt(pages[0].EncryptedPageToken, metaLifecycleTestEncryptionKey)
	require.NoError(t, decryptErr)
	assert.Equal(t, "page-access-token", plain)
	pathsMu.Lock()
	observedPaths := append([]string(nil), paths...)
	pathsMu.Unlock()
	assert.ElementsMatch(t, []string{
		"/v25.0/" + metaLifecycleTestUserID + "/assigned_pages",
		"/v25.0/" + metaLifecycleTestUserID + "/accounts",
		"/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages",
	}, observedPaths)
}

func TestMetaMessengerInteractiveProviderBudgetLeavesIngressHeadroom(t *testing.T) {
	assert.Less(
		t,
		metaMessengerCallbackOperationLimit+metaMessengerCallbackNonProviderOverheadReserve,
		metaMessengerProductionIngressIdleLimit,
	)
	assert.LessOrEqual(t, metaMessengerGraphHTTPTimeout, metaMessengerCallbackOperationLimit)

	ctx, cancel := metaMessengerCallbackContext(nil)
	defer cancel()
	deadline, ok := ctx.Deadline()
	require.True(t, ok)
	remaining := time.Until(deadline)
	assert.LessOrEqual(t, remaining, metaMessengerCallbackOperationLimit)
	assert.Greater(t, remaining, metaMessengerCallbackOperationLimit-time.Second)
}

func TestExchangeMetaMessengerPageLookupGuidance(t *testing.T) {
	redisClient := testutil.SetupTestRedis(t)
	if redisClient == nil && strings.TrimSpace(os.Getenv("TEST_REDIS_URL")) == "" {
		t.Skip("TEST_REDIS_URL is required for the callback response test")
	}
	require.NotNil(t, redisClient)
	app, org, _, user := newMetaLifecycleAuthorizationFixture(t)
	app.Redis = redisClient
	// Authorization caches this fixture's membership independently of the nonce.
	permissionKey := userPermissionsCachePrefix + user.ID.String() + ":" + org.ID.String()
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		defer cancel()
		removed, err := redisClient.Del(ctx, permissionKey).Result()
		assert.NoError(t, err)
		assert.Equal(t, int64(1), removed)
	})
	lastReference := ""
	for _, tc := range []struct {
		name   string
		status int
		want   string
	}{
		{"timeout", http.StatusGatewayTimeout, "messenger_page_lookup_timeout"},
		{"denied", http.StatusForbidden, "messenger_portfolio_access_denied"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var logs bytes.Buffer
			app.Log = metaMessengerDebugTestLogger(&logs)
			var calls atomic.Int32
			graph := newMetaMessengerInventoryTransportApp(func(req *http.Request) (*http.Response, error) {
				status, body := http.StatusOK, `{"data":[]}`
				switch req.URL.Path {
				case "/v25.0/oauth/access_token":
					body = `{"access_token":"system-user-token","token_type":"bearer"}`
				case "/v25.0/debug_token":
					body = `{"data":{"app_id":"100000000000001","type":"SYSTEM_USER","is_valid":true,"scopes":["public_profile","pages_show_list","pages_manage_metadata","pages_messaging"],"user_id":"900000000000001"}}`
				case "/v25.0/me":
					body = `{"id":"900000000000001","client_business_id":"200000000000001"}`
				case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
					calls.Add(1)
					status, body = tc.status, `{"error":{"code":200,"error_subcode":0,"message":"private"}}`
				}
				return &http.Response{Request: req, StatusCode: status, Body: io.NopCloser(strings.NewReader(body))}, nil
			})
			app.Config, app.HTTPClient = graph.Config, graph.HTTPClient
			app.Config.MetaMessenger.AllowedOrganizationIDs = org.ID.String()
			begin := testutil.NewJSONRequest(t, map[string]any{})
			require.NoError(t, app.beginMetaMessengerOnboarding(t.Context(), begin, org.ID, user.ID, uuid.Nil))
			var start startMetaMessengerOnboardingResponse
			testutil.ParseEnvelopeResponse(t, begin, &start)
			require.NotEmpty(t, start.Nonce)
			require.Regexp(t, "^MR-[0-9a-f]{12}$", start.SupportReference)
			require.NotEqual(t, lastReference, start.SupportReference)
			lastReference = start.SupportReference
			issued := logs.String()
			require.Equal(t, 1, strings.Count(issued, "support_reference="+start.SupportReference))
			require.Contains(t, issued, "phase=start")
			require.Contains(t, issued, "step=issued")
			require.NotContains(t, issued, "phase=callback")
			for _, secret := range []string{start.Nonce, org.ID.String(), user.ID.String()} {
				require.NotContains(t, issued, secret)
			}
			key := metaMessengerStartStateKey(org.ID, user.ID, start.Nonce)
			defer func() { _ = redisClient.Del(t.Context(), key).Err() }()
			request := testutil.NewJSONRequest(t, exchangeMetaMessengerOnboardingRequest{Code: "single-use-code", Nonce: start.Nonce})
			testutil.SetAuthContext(request, org.ID, user.ID)
			testutil.SetHeader(request, "X-Organization-ID", org.ID.String())
			require.NoError(t, app.ExchangeMetaMessengerOnboarding(request))
			require.Equal(t, int32(1), calls.Load())
			trace := logs.String()
			require.Equal(t, 2, strings.Count(trace, "support_reference="+start.SupportReference))
			require.Equal(t, 1, strings.Count(trace, "phase=start"))
			require.Equal(t, 1, strings.Count(trace, "phase=callback"))
			for _, line := range strings.Split(trace, "\n") {
				if strings.Contains(line, "phase=callback") {
					require.Contains(t, line, "support_reference="+start.SupportReference)
					require.Contains(t, line, "step=discovery")
					require.Contains(t, line, "stage=owned_pages")
					require.Contains(t, line, "handler_status=502")
					if tc.status == http.StatusForbidden {
						require.Contains(t, line, "meta_http_status=403")
					} else {
						require.Contains(t, line, "meta_http_status=504")
					}
					for _, sensitive := range []string{start.Nonce, "single-use-code", "system-user-token", "private", org.ID.String(), user.ID.String()} {
						require.NotContains(t, line, sensitive)
					}
				}
			}
			require.Equal(t, http.StatusBadGateway, testutil.GetResponseStatusCode(request))
			require.ErrorIs(t, redisClient.Get(t.Context(), key).Err(), redis.Nil)
			var got map[string]any
			testutil.ParseJSONResponse(t, request, &got)
			require.Equal(t, map[string]any{
				"status": "error", "message": "Meta Page ownership could not be verified", "data": nil, "error_type": tc.want,
			}, got)
		})
	}
}

func TestExchangeMetaMessengerEarlyTransportGuidance(t *testing.T) {
	redisClient := testutil.SetupTestRedis(t)
	if redisClient == nil && strings.TrimSpace(os.Getenv("TEST_REDIS_URL")) == "" {
		t.Skip("TEST_REDIS_URL is required for the callback response test")
	}
	require.NotNil(t, redisClient)
	app, org, _, user := newMetaLifecycleAuthorizationFixture(t)
	app.Redis = redisClient
	permissionKey := userPermissionsCachePrefix + user.ID.String() + ":" + org.ID.String()
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		defer cancel()
		removed, err := redisClient.Del(ctx, permissionKey).Result()
		assert.NoError(t, err)
		assert.Equal(t, int64(1), removed)
	})

	const (
		privateCode       = "private-synthetic-callback-code"
		providerError     = `{"error":{"code":200,"error_subcode":0,"message":"private 504 timeout","type":"private-type","fbtrace_id":"private-trace"}}`
		inspectionRefusal = "Meta authorization could not be verified; start again"
	)
	for _, phase := range []string{"exchange", "inspection"} {
		for _, tc := range []struct {
			name              string
			status            int
			failure           error
			inspectionMessage string
			timeout           bool
		}{
			{"http_504", http.StatusGatewayTimeout, nil, inspectionRefusal, true},
			{"deadline", 0, context.DeadlineExceeded, "Meta provider request timed out", true},
			{"denied", http.StatusForbidden, nil, inspectionRefusal, false},
			{"http_502", http.StatusBadGateway, nil, inspectionRefusal, false},
			{"transport", 0, errors.New("private transport 504 timeout"), "meta provider request failed", false},
			{"canceled", 0, context.Canceled, "Meta provider request was canceled", false},
		} {
			t.Run(phase+"_"+tc.name, func(t *testing.T) {
				var logs bytes.Buffer
				app.Log = metaMessengerDebugTestLogger(&logs)
				var exchanges, inspections, unexpected atomic.Int32
				graph := newMetaMessengerInventoryTransportApp(func(req *http.Request) (*http.Response, error) {
					if req.Body != nil {
						defer func() { _ = req.Body.Close() }()
					}
					status, body := tc.status, providerError
					switch req.Method + " " + req.URL.Path {
					case "POST /v25.0/oauth/access_token":
						exchanges.Add(1)
						if phase == "inspection" {
							status, body = http.StatusOK, `{"access_token":"private-synthetic-access","token_type":"bearer"}`
						}
					case "GET /v25.0/debug_token":
						inspections.Add(1)
					default:
						unexpected.Add(1)
						return nil, errors.New("unexpected inventory call")
					}
					if status == 0 {
						return nil, tc.failure
					}
					return &http.Response{Request: req, StatusCode: status, Body: io.NopCloser(strings.NewReader(body))}, nil
				})
				app.Config, app.HTTPClient = graph.Config, graph.HTTPClient
				app.Config.MetaMessenger.AllowedOrganizationIDs = org.ID.String()
				begin := testutil.NewJSONRequest(t, map[string]any{})
				require.NoError(t, app.beginMetaMessengerOnboarding(t.Context(), begin, org.ID, user.ID, uuid.Nil))
				var start startMetaMessengerOnboardingResponse
				testutil.ParseEnvelopeResponse(t, begin, &start)
				require.NotEmpty(t, start.Nonce)
				key := metaMessengerStartStateKey(org.ID, user.ID, start.Nonce)
				defer func() { _ = redisClient.Del(t.Context(), key).Err() }()
				exists, err := redisClient.Exists(t.Context(), key).Result()
				require.NoError(t, err)
				require.Equal(t, int64(1), exists)

				status, message, wantInspections := http.StatusBadGateway, "Meta could not complete Messenger authorization", int32(0)
				if phase == "inspection" {
					status, message, wantInspections = http.StatusBadRequest, tc.inspectionMessage, 1
				}
				callback := func(wantStatus int) map[string]any {
					t.Helper()
					req := testutil.NewJSONRequest(t, exchangeMetaMessengerOnboardingRequest{Code: privateCode, Nonce: start.Nonce})
					testutil.SetAuthContext(req, org.ID, user.ID)
					testutil.SetHeader(req, "X-Organization-ID", org.ID.String())
					require.NoError(t, app.ExchangeMetaMessengerOnboarding(req))
					require.Equal(t, wantStatus, testutil.GetResponseStatusCode(req))
					require.ErrorIs(t, redisClient.Get(t.Context(), key).Err(), redis.Nil)
					require.Equal(t, int32(1), exchanges.Load())
					require.Equal(t, wantInspections, inspections.Load())
					require.Zero(t, unexpected.Load())
					var got map[string]any
					testutil.ParseJSONResponse(t, req, &got)
					return got
				}
				got := callback(status)
				require.Equal(t, map[string]any{
					"status": "error", "message": "Messenger onboarding session is invalid or expired", "data": nil,
				}, callback(http.StatusBadRequest))

				// Exact envelopes exclude provider diagnostics, codes, tokens and nonce.
				want := map[string]any{"status": "error", "message": message, "data": nil}
				if tc.timeout {
					want["error_type"] = "messenger_authorization_timeout"
				}
				require.Equal(t, want, got)
				trace := logs.String()
				require.Equal(t, 2, strings.Count(trace, "support_reference="+start.SupportReference))
				require.Equal(t, 1, strings.Count(trace, "phase=start"))
				require.Equal(t, 1, strings.Count(trace, "phase=callback"))
				require.Contains(t, trace, "step="+phase)
				require.NotContains(t, trace, privateCode)
				require.NotContains(t, trace, start.Nonce)
				require.NotContains(t, trace, "private-synthetic-access")
				require.NotContains(t, trace, "private-trace")
			})
		}
	}
}

func TestExchangeMetaMessengerOnboardingLaunchNonceAllowsOneCodeExchange(t *testing.T) {
	for _, testCase := range []struct {
		name           string
		concurrentCode string
		timeoutStep    string
	}{
		{name: "same_code", concurrentCode: "single-use-code"},
		{name: "different_code", concurrentCode: "different-code"},
		{name: "selection_inspection", concurrentCode: "different-code", timeoutStep: "inspection"},
		{name: "selection_identity", concurrentCode: "different-code", timeoutStep: "identity"},
		{name: "selection_ownership", concurrentCode: "different-code", timeoutStep: "ownership"},
		{name: "selection_binding", concurrentCode: "different-code", timeoutStep: "binding"},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			redisClient := testutil.SetupTestRedis(t)
			if redisClient == nil {
				if strings.TrimSpace(os.Getenv("TEST_REDIS_URL")) == "" {
					t.Skip("TEST_REDIS_URL is required for the callback replay-resistance test")
				}
				require.NotNil(t, redisClient, "configured test Redis must be reachable")
			}
			app, organization, _, user := newMetaLifecycleAuthorizationFixture(t)
			app.Redis = redisClient
			var logs bytes.Buffer
			app.Log = metaMessengerDebugTestLogger(&logs)
			var selecting atomic.Bool
			var mutations atomic.Int32
			t.Cleanup(func() {
				cleanupCtx, cancel := context.WithTimeout(context.Background(), time.Second)
				defer cancel()
				_, err := redisClient.Del(cleanupCtx, userPermissionsCachePrefix+user.ID.String()+":"+organization.ID.String(),
					"meta-messenger:rate:select:"+organization.ID.String()+":"+user.ID.String()).Result()
				assert.NoError(t, err)
			})
			app.Config.App.EncryptionKey = metaLifecycleTestEncryptionKey
			app.Config.MetaRegistry.Enabled = true
			app.Config.MetaMessenger = configpkg.MetaMessengerConfig{
				Enabled: true, AppID: metaLifecycleTestAppID, ConfigID: metaLifecycleTestConfigID,
				AppSecret: metaLifecycleTestAppSecret, GraphAPIVersion: "v25.0",
				GraphBaseURL: "https://graph.meta.test", ReReplyBaseURL: "https://app.example.test",
				RelayBaseURL:           "https://relay.example.test",
				AllowedOrganizationIDs: organization.ID.String(),
			}

			settings, err := app.metaMessengerOnboardingSettings()
			require.NoError(t, err)
			nonce := "nonce-" + uuid.NewString()
			startState := metaMessengerStartState{
				OrganizationID: organization.ID.String(), UserID: user.ID.String(), Nonce: nonce,
				ConfigFingerprint: app.metaMessengerOnboardingRuntimeFingerprint(settings),
				ExpiresAt:         time.Now().UTC().Add(metaMessengerOnboardingStateTTL),
			}
			if testCase.name != "different_code" {
				startState.SupportReference = "MR-0a11111111bf"
			}
			stateJSON, err := json.Marshal(startState)
			require.NoError(t, err)
			startKey := metaMessengerStartStateKey(organization.ID, user.ID, nonce)
			require.NoError(t, redisClient.Set(t.Context(), startKey, stateJSON, metaMessengerOnboardingStateTTL).Err())

			exchangeStarted := make(chan struct{})
			releaseExchange := make(chan struct{})
			var exchangeStartedOnce sync.Once
			var releaseOnce sync.Once
			t.Cleanup(func() {
				releaseOnce.Do(func() { close(releaseExchange) })
				cleanupCtx, cleanupCancel := context.WithTimeout(context.Background(), time.Second)
				defer cleanupCancel()
				_ = redisClient.Del(cleanupCtx, startKey).Err()
			})
			var oauthExchangeCalls atomic.Int32
			var oauthDeadlineRemaining atomic.Int64
			app.HTTPClient = &http.Client{Transport: metaMessengerRoundTripFunc(func(request *http.Request) (*http.Response, error) {
				response := func(status int, body string) *http.Response {
					return &http.Response{
						StatusCode: status,
						Header:     http.Header{"Content-Type": []string{"application/json"}},
						Body:       io.NopCloser(strings.NewReader(body)),
						Request:    request,
					}
				}
				if selecting.Load() {
					if request.Method != http.MethodGet {
						mutations.Add(1)
					}
					step := ""
					switch request.URL.Path {
					case "/v25.0/debug_token":
						step = "inspection"
						if request.URL.Query().Get("input_token") == "page-access-token" {
							step = "binding"
						}
					case "/v25.0/me":
						step = "identity"
					case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
						step = "ownership"
					}
					if step != "" && testCase.timeoutStep == step {
						return response(http.StatusGatewayTimeout, "synthetic upstream timeout"), nil
					}
				}
				switch request.URL.Path {
				case "/v25.0/oauth/access_token":
					oauthExchangeCalls.Add(1)
					if deadline, ok := request.Context().Deadline(); ok {
						oauthDeadlineRemaining.Store(int64(time.Until(deadline)))
					}
					exchangeStartedOnce.Do(func() { close(exchangeStarted) })
					select {
					case <-releaseExchange:
					case <-request.Context().Done():
						return nil, request.Context().Err()
					}
					return response(http.StatusOK, `{"access_token":"system-user-token","token_type":"bearer"}`), nil
				case "/v25.0/debug_token":
					return response(http.StatusOK, `{"data":{"app_id":"100000000000001","type":"SYSTEM_USER","is_valid":true,"scopes":["public_profile","pages_show_list","pages_manage_metadata","pages_messaging"],"user_id":"900000000000001"}}`), nil
				case "/v25.0/me":
					return response(http.StatusOK, `{"id":"900000000000001","client_business_id":"200000000000001"}`), nil
				case "/v25.0/" + metaLifecycleTestUserID + "/assigned_pages":
					return response(http.StatusOK, `{"data":[{"id":"700000000000001","name":"Review Page","tasks":["MESSAGING","MODERATE"]}]}`), nil
				case "/v25.0/" + metaLifecycleTestUserID + "/accounts":
					return response(http.StatusOK, `{"data":[{"id":"700000000000001","name":"Review Page","tasks":["MESSAGING","MODERATE"],"access_token":"page-access-token"}]}`), nil
				case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
					if selecting.Load() && testCase.timeoutStep == "" {
						return response(http.StatusForbidden, `{"error":{"code":200,"error_subcode":0,"message":"private-ownership-data"}}`), nil
					}
					return response(http.StatusOK, `{"data":[{"id":"700000000000001","name":"Review Page"}]}`), nil
				default:
					return response(http.StatusNotFound, `{"error":{"type":"OAuthException","code":100}}`), nil
				}
			})}

			newRequest := func(code string) *fastglue.Request {
				request := testutil.NewJSONRequest(t, exchangeMetaMessengerOnboardingRequest{Code: code, Nonce: nonce})
				testutil.SetAuthContext(request, organization.ID, user.ID)
				testutil.SetHeader(request, "X-Organization-ID", organization.ID.String())
				return request
			}
			firstRequest := newRequest("single-use-code")
			firstDone := make(chan error, 1)
			go func() { firstDone <- app.ExchangeMetaMessengerOnboarding(firstRequest) }()
			select {
			case <-exchangeStarted:
			case <-time.After(5 * time.Second):
				t.Fatal("first callback did not reach the authorization-code exchange")
			}

			concurrentRequest := newRequest(testCase.concurrentCode)
			require.NoError(t, app.ExchangeMetaMessengerOnboarding(concurrentRequest))
			testutil.AssertErrorResponse(
				t, concurrentRequest, fasthttp.StatusBadRequest,
				"Messenger onboarding session is invalid or expired",
			)
			assert.Equal(t, int32(1), oauthExchangeCalls.Load())
			remaining := time.Duration(oauthDeadlineRemaining.Load())
			// The Graph client's per-request timeout is intentionally tighter than
			// the enclosing callback budget, so the transport observes 30s here.
			assert.LessOrEqual(t, remaining, metaMessengerGraphHTTPTimeout)
			assert.Greater(t, remaining, metaMessengerGraphHTTPTimeout-10*time.Second)

			releaseOnce.Do(func() { close(releaseExchange) })
			select {
			case err = <-firstDone:
				require.NoError(t, err)
			case <-time.After(5 * time.Second):
				t.Fatal("first callback did not complete after the provider was released")
			}
			require.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(firstRequest))
			var exchangeResponse exchangeMetaMessengerOnboardingResponse
			testutil.ParseEnvelopeResponse(t, firstRequest, &exchangeResponse)
			require.NotEmpty(t, exchangeResponse.SessionID)
			selectionKey := metaMessengerSelectionStateKey(organization.ID, user.ID, exchangeResponse.SessionID)
			t.Cleanup(func() {
				cleanupCtx, cleanupCancel := context.WithTimeout(context.Background(), time.Second)
				defer cleanupCancel()
				_ = redisClient.Del(cleanupCtx, selectionKey).Err()
			})
			selectionJSON, err := redisClient.Get(t.Context(), selectionKey).Bytes()
			require.NoError(t, err)
			var selection metaMessengerSelectionSession
			require.NoError(t, json.Unmarshal(selectionJSON, &selection))
			assert.Equal(t, exchangeResponse.SessionID, selection.SessionID)
			require.Equal(t, startState.SupportReference, selection.SupportReference)
			if startState.SupportReference == "" {
				require.NotContains(t, logs.String(), "support_reference=")
			} else {
				selecting.Store(true)
				req := testutil.NewJSONRequest(t, selectMetaMessengerOnboardingRequest{
					SessionID: selection.SessionID, BusinessID: metaLifecycleTestBusinessID, PageID: metaLifecycleTestPageID,
				})
				testutil.SetAuthContext(req, organization.ID, user.ID)
				testutil.SetHeader(req, "X-Organization-ID", organization.ID.String())
				require.NoError(t, app.SelectMetaMessengerOnboarding(req))
				require.Equal(t, http.StatusBadRequest, testutil.GetResponseStatusCode(req))
				require.ErrorIs(t, redisClient.Get(t.Context(), selectionKey).Err(), redis.Nil)
				trace := logs.String()
				require.Equal(t, 2, strings.Count(trace, "support_reference="+startState.SupportReference))
				var got map[string]any
				testutil.ParseJSONResponse(t, req, &got)
				require.Zero(t, mutations.Load())
				require.NotContains(t, trace, "step=save")
				require.NotContains(t, trace, "step=subscription")
				if testCase.timeoutStep == "" {
					require.Equal(t, map[string]any{"status": "error", "message": "The selected Page is no longer owned or accessible", "data": nil}, got)
					require.Contains(t, trace, "step=ownership")
					require.Contains(t, trace, "stage=owned_pages")
					require.Contains(t, trace, "meta_http_status=403")
				} else {
					require.Equal(t, map[string]any{"status": "error", "message": "Messenger Page verification timed out. Start again with Facebook.", "data": nil, "error_type": "messenger_selection_timeout"}, got)
					require.Contains(t, trace, "step="+testCase.timeoutStep)
					require.Contains(t, trace, "meta_http_status=504")
					require.NotContains(t, trace, "synthetic upstream timeout")
				}
				for _, marker := range []string{"phase=callback", "step=inventory_ready", "handler_status=200", "phase=select", "handler_status=400"} {
					require.Contains(t, trace, marker)
				}
				for _, private := range []string{nonce, selection.SessionID, "system-user-token", "page-access-token", "private-ownership-data"} {
					require.NotContains(t, trace, private)
				}
			}

			replayRequest := newRequest("single-use-code")
			require.NoError(t, app.ExchangeMetaMessengerOnboarding(replayRequest))
			testutil.AssertErrorResponse(
				t, replayRequest, fasthttp.StatusBadRequest,
				"Messenger onboarding session is invalid or expired",
			)
			assert.Equal(t, int32(1), oauthExchangeCalls.Load())
		})
	}
}

func TestDiscoverMetaMessengerSystemUserInventoryStartsIndependentEdgesInParallel(t *testing.T) {
	started := make(chan string, 4)
	release := make(chan struct{})
	var releaseOnce sync.Once
	t.Cleanup(func() { releaseOnce.Do(func() { close(release) }) })
	var inFlight atomic.Int32
	var maxInFlight atomic.Int32

	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		current := inFlight.Add(1)
		defer inFlight.Add(-1)
		for {
			maximum := maxInFlight.Load()
			if current <= maximum || maxInFlight.CompareAndSwap(maximum, current) {
				break
			}
		}
		select {
		case started <- request.URL.Path:
		case <-request.Context().Done():
			return
		default:
			http.Error(writer, "unexpected duplicate inventory request", http.StatusInternalServerError)
			return
		}
		select {
		case <-release:
		case <-request.Context().Done():
			return
		}
		writer.Header().Set("Content-Type", "application/json")
		switch request.URL.Path {
		case "/v25.0/" + metaLifecycleTestUserID + "/assigned_pages":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Assigned Page","tasks":["MESSAGING","MODERATE"]}]}`))
		case "/v25.0/" + metaLifecycleTestUserID + "/accounts":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Account Page","tasks":["MESSAGING","MODERATE"],"access_token":"page-access-token"}]}`))
		case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Owned Page"}]}`))
		case "/v25.0/" + metaLifecycleTestBusinessID + "/client_pages":
			_, _ = writer.Write([]byte(`{"data":[]}`))
		default:
			http.Error(writer, "unexpected endpoint", http.StatusNotFound)
		}
	}))
	defer server.Close()

	type inventoryResult struct {
		businesses []metaMessengerBusinessSummary
		pages      []metaMessengerStoredPage
		err        error
	}
	result := make(chan inventoryResult, 1)
	app := newMetaLifecycleGraphApp(t, server)
	go func() {
		businesses, pages, err := app.discoverMetaMessengerSystemUserInventory(
			t.Context(),
			"system-user-token",
			metaMessengerTokenInspection{
				AppID: metaLifecycleTestAppID, Type: metaMessengerTokenKindSystemUser,
				UserID: metaLifecycleTestUserID, Scopes: append([]string(nil), metaMessengerRequiredScopes...),
				CheckedAt: time.Now().UTC(),
			},
			metaMessengerPlatformUser{
				UserID: metaLifecycleTestUserID, TokenKind: metaMessengerTokenKindSystemUser,
				ClientBusinessID: metaLifecycleTestBusinessID,
			},
		)
		result <- inventoryResult{businesses: businesses, pages: pages, err: err}
	}()

	watchdog, cancelWatchdog := context.WithTimeout(t.Context(), 2*time.Second)
	defer cancelWatchdog()
	seen := make(map[string]struct{}, 4)
	for len(seen) < 4 {
		select {
		case path := <-started:
			seen[path] = struct{}{}
		case <-watchdog.Done():
			releaseOnce.Do(func() { close(release) })
			t.Fatal("independent Meta inventory edges did not start concurrently")
		}
	}
	releaseOnce.Do(func() { close(release) })

	var discovered inventoryResult
	select {
	case discovered = <-result:
	case <-watchdog.Done():
		releaseOnce.Do(func() { close(release) })
		t.Fatal("concurrent Meta inventory discovery did not finish")
	}
	require.NoError(t, discovered.err)
	require.Len(t, discovered.businesses, 1)
	require.Len(t, discovered.pages, 1)
	assert.Equal(t, int32(4), maxInFlight.Load())
	assert.ElementsMatch(t, []string{
		"/v25.0/" + metaLifecycleTestUserID + "/assigned_pages",
		"/v25.0/" + metaLifecycleTestUserID + "/accounts",
		"/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages",
		"/v25.0/" + metaLifecycleTestBusinessID + "/client_pages",
	}, stringSetValues(seen))
}

func newMetaMessengerInventoryTransportApp(rt metaMessengerRoundTripFunc) *App {
	return &App{
		Config: &configpkg.Config{
			App:          configpkg.AppConfig{Environment: "test", EncryptionKey: metaLifecycleTestEncryptionKey},
			MetaRegistry: configpkg.MetaRegistryConfig{Enabled: true},
			MetaMessenger: configpkg.MetaMessengerConfig{
				Enabled: true, AppID: metaLifecycleTestAppID, ConfigID: metaLifecycleTestConfigID,
				AppSecret: metaLifecycleTestAppSecret, GraphAPIVersion: "v25.0",
				GraphBaseURL: "https://graph.meta.test", ReReplyBaseURL: "https://app.example.test",
				RelayBaseURL: "https://relay.example.test", AllowDevelopmentUserToken: true,
			},
		},
		HTTPClient: &http.Client{Transport: rt},
	}
}

func TestMetaMessengerPageLookupGuidance(t *testing.T) {
	const (
		owned       = metaLifecycleTestBusinessID + "/owned_pages"
		assigned    = metaLifecycleTestUserID + "/assigned_pages"
		denied      = `{"error":{"code":200,"error_subcode":0,"type":"private-type","fbtrace_id":"private-trace"}}`
		timeoutHint = "messenger_page_lookup_timeout"
		deniedHint  = "messenger_portfolio_access_denied"
	)
	for _, tc := range []struct {
		name, edge string
		status     int
		body       string
		failure    error
		want       string
	}{
		{"deadline", owned, 0, "", context.DeadlineExceeded, timeoutHint},
		{"gateway", assigned, 504, "private body", nil, timeoutHint},
		{"owned", owned, 403, denied, nil, deniedHint},
		{"user_owned", owned, 403, `{"error":{"code":200,"error_subcode":0,"is_transient":false}}`, nil, deniedHint},
		{"transient", owned, 403, `{"error":{"code":200,"error_subcode":0,"is_transient":true}}`, nil, ""},
		{"invalid_transient", owned, 403, `{"error":{"code":200,"error_subcode":0,"is_transient":"false"}}`, nil, ""},
		{"invalid_body", owned, 403, `{"error":{"code":200,"error_subcode":"unknown"}}`, nil, ""},
		{"missing_subcode", owned, 403, `{"error":{"code":200}}`, nil, ""},
		{"wrong_status", owned, 400, denied, nil, ""},
		{"wrong_code", owned, 403, `{"error":{"code":190,"error_subcode":0}}`, nil, ""},
		{"wrong_subcode", owned, 403, `{"error":{"code":200,"error_subcode":10}}`, nil, ""},
		{"wrong_edge", assigned, 403, denied, nil, ""},
		{"unstaged", "me", 403, denied, nil, ""},
		{"canceled", owned, 0, "", context.Canceled, ""},
		{"generic", owned, 0, "", errors.New("private transport timeout"), ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var calls atomic.Int32
			app := newMetaMessengerInventoryTransportApp(func(req *http.Request) (*http.Response, error) {
				path := strings.TrimPrefix(req.URL.Path, "/v25.0/")
				status, body := http.StatusOK, `{"data":[]}`
				switch path {
				case tc.edge:
					calls.Add(1)
					if tc.failure != nil {
						return nil, tc.failure
					}
					status, body = tc.status, tc.body
				case "me":
					body = `{"id":"900000000000001","client_business_id":"200000000000001"}`
				case "me/businesses":
					body = `{"data":[{"id":"200000000000001"}]}`
				}
				return &http.Response{Request: req, StatusCode: status, Body: io.NopCloser(strings.NewReader(body))}, nil
			})
			kind := metaMessengerTokenKindSystemUser
			if tc.name == "user_owned" {
				kind = metaMessengerTokenKindUser
			}
			_, businesses, pages, err := app.discoverMetaMessengerInventory(
				t.Context(), "synthetic", metaMessengerTokenInspection{Type: kind, BusinessEdgeProofRequired: true},
			)
			require.Error(t, err)
			require.Equal(t, int32(1), calls.Load())
			require.Empty(t, businesses)
			require.Empty(t, pages)

			request := testutil.NewJSONRequest(t, map[string]any{})
			require.NoError(t, sendMetaMessengerPageLookupError(request, err))
			require.Equal(t, http.StatusBadGateway, testutil.GetResponseStatusCode(request))
			want := map[string]any{"status": "error", "message": "Meta Page ownership could not be verified", "data": nil}
			if tc.want != "" {
				want["error_type"] = tc.want
			}
			var got map[string]any
			testutil.ParseJSONResponse(t, request, &got)
			require.Equal(t, want, got)
		})
	}
}

// Observe context deadlines at the database and Redis boundaries without
// waiting out the gateway or recording any request data.
type messengerEntryProbe struct {
	logger.Interface
	sql                 []time.Time
	rate, nonce, lookup time.Time
	forceTimeout        bool
}

func (p *messengerEntryProbe) Trace(ctx context.Context, _ time.Time, _ func() (string, int64), _ error) {
	deadline, _ := ctx.Deadline()
	p.sql = append(p.sql, deadline)
}
func (p *messengerEntryProbe) DialHook(next redis.DialHook) redis.DialHook { return next }
func (p *messengerEntryProbe) ProcessPipelineHook(next redis.ProcessPipelineHook) redis.ProcessPipelineHook {
	return next
}
func (p *messengerEntryProbe) ProcessHook(next redis.ProcessHook) redis.ProcessHook {
	return func(ctx context.Context, cmd redis.Cmder) error {
		deadline, _ := ctx.Deadline()
		switch cmd.Name() {
		case "eval", "evalsha":
			p.rate = deadline
		case "set":
			if key, ok := cmd.Args()[1].(string); ok && strings.HasPrefix(key, metaMessengerStartStatePrefix) {
				p.nonce = deadline
				if p.forceTimeout {
					return context.DeadlineExceeded
				}
			}
		case "getdel":
			p.lookup = deadline
			if p.forceTimeout {
				return context.DeadlineExceeded
			}
		}
		return next(ctx, cmd)
	}
}

func TestMetaMessengerEntryDeadlines(t *testing.T) {
	for _, tc := range []struct {
		name, phase string
		handler     func(*App, *fastglue.Request) error
		status      int
		hint        string
	}{
		{"status", "status", (*App).GetMetaMessengerOnboardingStatus, http.StatusOK, ""},
		{"start", "start", (*App).StartMetaMessengerOnboarding, http.StatusOK, ""},
		{"start_timeout", "start", (*App).StartMetaMessengerOnboarding, http.StatusServiceUnavailable, "messenger_start_timeout"},
		{"reconnect", "reconnect", (*App).ReconnectMetaMessengerOnboarding, http.StatusNotFound, ""},
		{"expired_callback", "callback", (*App).ExchangeMetaMessengerOnboarding, http.StatusBadRequest, ""},
		{"expired_selection", "select", (*App).SelectMetaMessengerOnboarding, http.StatusBadRequest, ""},
		{"selection_timeout", "select", (*App).SelectMetaMessengerOnboarding, http.StatusBadRequest, "messenger_selection_timeout"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			shared := testutil.SetupTestRedis(t)
			if shared == nil && strings.TrimSpace(os.Getenv("TEST_REDIS_URL")) == "" {
				t.Skip("TEST_REDIS_URL is required for the onboarding entry tests")
			}
			require.NotNil(t, shared)
			options := *shared.Options()
			client := redis.NewClient(&options)
			t.Cleanup(func() { assert.NoError(t, client.Close()) })
			app, org, _, user := newMetaLifecycleAuthorizationFixture(t)
			app.Redis = client
			app.Config.App.EncryptionKey = metaLifecycleTestEncryptionKey
			app.Config.MetaRegistry.Enabled = true
			app.Config.MetaMessenger = configpkg.MetaMessengerConfig{
				Enabled: true, AppID: metaLifecycleTestAppID, ConfigID: metaLifecycleTestConfigID, AppSecret: metaLifecycleTestAppSecret,
				GraphAPIVersion: "v25.0", GraphBaseURL: "https://graph.meta.test", ReReplyBaseURL: "https://app.example.test",
				RelayBaseURL: "https://relay.example.test", AllowedOrganizationIDs: org.ID.String(),
			}
			keys := []string{userPermissionsCachePrefix + user.ID.String() + ":" + org.ID.String(),
				"meta-messenger:rate:" + tc.phase + ":" + org.ID.String() + ":" + user.ID.String()}
			t.Cleanup(func() {
				ctx, cancel := context.WithTimeout(context.Background(), time.Second)
				defer cancel()
				assert.NoError(t, client.Del(ctx, keys...).Err())
			})
			probe := &messengerEntryProbe{Interface: app.DB.Logger, forceTimeout: tc.hint != ""}
			app.DB = app.DB.Session(&gorm.Session{Logger: probe})
			client.AddHook(probe)
			body := map[string]any{}
			switch tc.phase {
			case "select":
				body = map[string]any{"session_id": uuid.NewString(), "business_id": metaLifecycleTestBusinessID, "page_id": metaLifecycleTestPageID}
			case "callback":
				body = map[string]any{"nonce": uuid.NewString(), "code": "synthetic"}
			}
			req := testutil.NewJSONRequest(t, body)
			testutil.SetAuthContext(req, org.ID, user.ID)
			testutil.SetHeader(req, "X-Organization-ID", org.ID.String())
			testutil.SetPathParam(req, "id", uuid.NewString())
			started := time.Now()
			require.NoError(t, tc.handler(app, req))
			require.Equal(t, tc.status, testutil.GetResponseStatusCode(req))
			if tc.name == "start" {
				var issued startMetaMessengerOnboardingResponse
				testutil.ParseEnvelopeResponse(t, req, &issued)
				keys = append(keys, metaMessengerStartStateKey(org.ID, user.ID, issued.Nonce))
				require.NotEmpty(t, issued.Nonce)
			}
			if tc.hint != "" || tc.name == "expired_selection" {
				var got map[string]any
				testutil.ParseJSONResponse(t, req, &got)
				if tc.hint != "" {
					assert.Equal(t, tc.hint, got["error_type"])
				} else {
					assert.NotContains(t, got, "error_type")
				}
			}
			require.NotEmpty(t, probe.sql)
			deadline := probe.sql[0]
			assert.False(t, deadline.Before(started.Add(metaMessengerCallbackOperationLimit)))
			assert.False(t, deadline.After(time.Now().Add(metaMessengerCallbackOperationLimit)))
			for _, d := range probe.sql {
				assert.True(t, d.Equal(deadline), "workspace or account query reset its deadline")
			}
			if tc.phase != "status" && tc.phase != "callback" {
				assert.True(t, probe.rate.Equal(deadline), "rate limit deadline")
			}
			if tc.phase == "start" {
				assert.True(t, probe.nonce.Equal(deadline), "start state deadline")
			}
			if tc.phase == "select" || tc.phase == "callback" {
				assert.True(t, probe.lookup.Equal(deadline), "one-time lookup deadline")
			}
		})
	}
}

func TestMetaMessengerSelectionVerificationDeadline(t *testing.T) {
	start := time.Now().Add(-metaMessengerCallbackOperationLimit - time.Second)
	parent, cancelParent := context.WithTimeout(t.Context(), metaMessengerProviderOperationLimit)
	defer cancelParent()
	check, cancel := metaMessengerSelectionVerificationContext(parent, start)
	defer cancel()
	require.ErrorIs(t, check.Err(), context.DeadlineExceeded)
	require.NoError(t, parent.Err())
	for _, cause := range []error{check.Err(), &metaMessengerRevalidationError{Stage: metaMessengerRevalidationStageOwnedPages, cause: check.Err()}, context.Canceled, errors.New("refused")} {
		req := testutil.NewJSONRequest(t, map[string]any{})
		require.NoError(t, sendMetaMessengerSelectionVerificationError(req, "verification failed", cause))
		require.Equal(t, http.StatusBadRequest, testutil.GetResponseStatusCode(req))
		var got map[string]any
		testutil.ParseJSONResponse(t, req, &got)
		if errors.Is(cause, context.DeadlineExceeded) {
			require.Equal(t, "messenger_selection_timeout", got["error_type"])
		} else {
			require.NotContains(t, got, "error_type")
			require.Equal(t, "verification failed", got["message"])
		}
	}
}

func TestMetaMessengerSessionDeadlineHint(t *testing.T) {
	for _, cause := range []error{context.DeadlineExceeded, context.Canceled, errors.New("unavailable")} {
		req := testutil.NewJSONRequest(t, map[string]any{})
		const message = "Messenger Page selection is unavailable"
		require.NoError(t, sendMetaMessengerSessionError(req, message, cause))
		require.Equal(t, http.StatusServiceUnavailable, testutil.GetResponseStatusCode(req))
		var got map[string]any
		testutil.ParseJSONResponse(t, req, &got)
		want := map[string]any{"status": "error", "message": message, "data": nil}
		if cause == context.DeadlineExceeded {
			want["error_type"] = "messenger_authorization_timeout"
		}
		require.Equal(t, want, got)
	}
}

func TestMetaMessengerDiscoveryIncompleteResponse(t *testing.T) {
	const denied = `{"error":{"code":200,"error_subcode":0,"message":"private-detail"}}`
	const timeoutHint = "messenger_page_lookup_timeout"
	const deniedHint = "messenger_portfolio_access_denied"
	for _, tc := range []struct {
		name     string
		status   int
		readErr  error
		tooLarge bool
		want     string
	}{
		{"gateway_short", 504, io.ErrUnexpectedEOF, false, timeoutHint},
		{"gateway_large", 504, nil, true, timeoutHint},
		{"gateway_complete", 504, nil, false, timeoutHint},
		{"gateway_canceled", 504, context.Canceled, false, ""},
		{"gateway_deadline", 504, context.DeadlineExceeded, false, timeoutHint},
		{"forbidden_short", 403, io.ErrUnexpectedEOF, false, ""},
		{"forbidden_large", 403, nil, true, ""},
		{"forbidden_complete", 403, nil, false, deniedHint},
		{"bad_gateway_short", 502, io.ErrUnexpectedEOF, false, ""},
		{"ok_short", 200, errors.New("private-detail 504"), false, ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var ownedCalls atomic.Int32
			app := newMetaMessengerInventoryTransportApp(func(req *http.Request) (*http.Response, error) {
				status := http.StatusOK
				var body io.Reader = strings.NewReader(`{"data":[]}`)
				switch req.URL.Path {
				case "/v25.0/" + metaLifecycleTestUserID + "/assigned_pages",
					"/v25.0/" + metaLifecycleTestUserID + "/accounts":
				case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
					ownedCalls.Add(1)
					status = tc.status
					// Even a complete-looking JSON prefix is untrusted if the read fails.
					body = strings.NewReader(denied)
					if tc.readErr != nil {
						body = io.MultiReader(body, iotest.ErrReader(tc.readErr))
					} else if tc.tooLarge {
						body = io.MultiReader(body, strings.NewReader(strings.Repeat(" ", int(metaMessengerGraphMaxResponse))))
					}
				default:
					return nil, errors.New("unexpected inventory endpoint")
				}
				return &http.Response{Request: req, StatusCode: status, Body: io.NopCloser(body)}, nil
			})
			businesses, pages, err := app.discoverMetaMessengerSystemUserInventory(
				t.Context(), "synthetic", metaMessengerTokenInspection{BusinessEdgeProofRequired: true},
				metaMessengerPlatformUser{
					UserID: metaLifecycleTestUserID, TokenKind: metaMessengerTokenKindSystemUser,
					ClientBusinessID: metaLifecycleTestBusinessID,
				},
			)
			require.Equal(t, int32(1), ownedCalls.Load())
			require.Nil(t, businesses)
			require.Nil(t, pages)
			var stage *metaMessengerRevalidationError
			require.ErrorAs(t, err, &stage)
			require.Equal(t, metaMessengerRevalidationStageOwnedPages, stage.Stage)
			require.Equal(t, tc.readErr == context.Canceled, errors.Is(err, context.Canceled))
			require.Equal(t, tc.readErr == context.DeadlineExceeded, errors.Is(err, context.DeadlineExceeded))
			request := testutil.NewJSONRequest(t, map[string]any{})
			require.NoError(t, sendMetaMessengerPageLookupError(request, err))
			require.Equal(t, http.StatusBadGateway, testutil.GetResponseStatusCode(request))
			var got map[string]any
			testutil.ParseJSONResponse(t, request, &got)
			want := map[string]any{"status": "error", "message": "Meta Page ownership could not be verified", "data": nil}
			if tc.want != "" {
				want["error_type"] = tc.want
			}
			assert.Equal(t, want, got)

			var logs bytes.Buffer
			app.Log = metaMessengerDebugTestLogger(&logs)
			app.logMessengerAttempt(request, "MR-123456abcdef", "callback", "discovery", time.Now(), err)
			line := logs.String()
			assert.Contains(t, line, "stage=owned_pages")
			assert.Contains(t, line, "handler_status=502")
			assert.NotContains(t, line, "private-detail")
			if tc.readErr == io.ErrUnexpectedEOF || tc.tooLarge {
				assert.Equal(t, tc.status == http.StatusGatewayTimeout, strings.Contains(line, "meta_http_status=504"))
				assert.NotContains(t, line, "meta_code=")
				assert.NotContains(t, line, "meta_subcode=")
				assert.Empty(t, metaMessengerAuthorizationHint(err))
				outcome, reason := classifyMetaMessengerRevalidationError(err)
				assert.Equal(t, "transient", outcome)
				assert.Equal(t, "provider_revalidation_failed", reason)
			}
		})
	}
}

func TestMetaMessengerOwnedPagesDeadlineClassification(t *testing.T) {
	for _, phase := range []string{"request", "response body", "request canceled", "body canceled", "provider 504"} {
		t.Run(phase, func(t *testing.T) {
			var ownedCalls atomic.Int32
			app := newMetaMessengerInventoryTransportApp(func(req *http.Request) (*http.Response, error) {
				status := http.StatusOK
				var body io.Reader = strings.NewReader(`{"data":[]}`)
				switch req.URL.Path {
				case "/v25.0/" + metaLifecycleTestUserID + "/assigned_pages",
					"/v25.0/" + metaLifecycleTestUserID + "/accounts":
				case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
					ownedCalls.Add(1)
					switch phase {
					case "request":
						return nil, context.DeadlineExceeded
					case "response body":
						body = iotest.ErrReader(context.DeadlineExceeded)
					case "request canceled":
						return nil, context.Canceled
					case "body canceled":
						body = iotest.ErrReader(context.Canceled)
					case "provider 504":
						status = http.StatusGatewayTimeout
						body = strings.NewReader(`{"error":{"type":"OAuthException","code":2}}`)
					}
				default:
					return nil, errors.New("unexpected inventory endpoint")
				}
				return &http.Response{Request: req, StatusCode: status, Body: io.NopCloser(body)}, nil
			})
			businesses, pages, err := app.discoverMetaMessengerSystemUserInventory(
				t.Context(), "synthetic", metaMessengerTokenInspection{BusinessEdgeProofRequired: true},
				metaMessengerPlatformUser{
					UserID: metaLifecycleTestUserID, TokenKind: metaMessengerTokenKindSystemUser,
					ClientBusinessID: metaLifecycleTestBusinessID,
				},
			)
			require.Equal(t, int32(1), ownedCalls.Load())
			require.Nil(t, businesses)
			require.Nil(t, pages)
			var staged *metaMessengerRevalidationError
			require.ErrorAs(t, err, &staged)
			require.Equal(t, metaMessengerRevalidationStageOwnedPages, staged.Stage)
			assert.EqualError(t, err, "Meta Messenger Page revalidation failed at owned_pages")
			var provider *metaMessengerProviderError
			if phase == "provider 504" {
				require.ErrorAs(t, err, &provider)
				assert.Equal(t, http.StatusGatewayTimeout, provider.StatusCode)
				assert.Equal(t, 2, provider.Code)
				assert.NotErrorIs(t, err, context.DeadlineExceeded)
				return
			}
			// Preserve only the safe cause. The transport's URL must not survive.
			var transport *url.Error
			assert.False(t, errors.As(err, &transport))
			assert.False(t, errors.As(err, &provider))
			if strings.HasSuffix(phase, "canceled") {
				assert.ErrorIs(t, err, context.Canceled)
				assert.NotErrorIs(t, err, context.DeadlineExceeded)
			} else {
				assert.ErrorIs(t, err, context.DeadlineExceeded)
				assert.NotErrorIs(t, err, context.Canceled)
			}
		})
	}
}

func TestMetaMessengerOwnedPagesCursorProgress(t *testing.T) {
	for _, tc := range []struct {
		name         string
		cursors      []string
		wantRequests []string
		terminal     bool
	}{
		{"stalled", []string{"A", "A"}, []string{"", "A"}, false},
		{"cycle", []string{"A", "B", "A"}, []string{"", "A", "B"}, false},
		{"terminal cursor ignored", []string{"A", "B", "B"}, []string{"", "A", "B"}, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var requests []string
			app := newMetaMessengerInventoryTransportApp(func(req *http.Request) (*http.Response, error) {
				i := len(requests)
				requests = append(requests, req.URL.Query().Get("after"))
				// A stalled provider keeps returning the same page.
				after := tc.cursors[min(i, len(tc.cursors)-1)]
				next := "more"
				if tc.terminal && i == len(tc.cursors)-1 {
					next = ""
				}
				data := `[]`
				if i == 0 {
					data = `[{"id":"700000000000001","name":"Page"}]`
				}
				payload := `{"data":` + data + `,"paging":{"next":"` + next + `","cursors":{"after":"` + after + `"}}}`
				return &http.Response{Request: req, StatusCode: http.StatusOK, Body: io.NopCloser(strings.NewReader(payload))}, nil
			})
			pages, err := fetchMetaMessengerGraphList[metaMessengerGraphBusinessPage](
				app, t.Context(), metaLifecycleTestBusinessID+"/owned_pages",
				url.Values{"fields": {"id,name"}}, "synthetic", metaMessengerGraphMaxPageAssets,
			)
			if tc.terminal {
				require.NoError(t, err)
				require.Len(t, pages, 1)
				assert.Equal(t, metaLifecycleTestPageID, pages[0].ID)
			} else {
				require.Error(t, err)
				assert.Nil(t, pages)
			}
			assert.Equal(t, tc.wantRequests, requests)
		})
	}
}

func TestMetaMessengerParallelInventoryCancelsSiblingsAndPreservesStage(t *testing.T) {
	allStarted := make(chan struct{})
	var started atomic.Int32
	var startedOnce sync.Once
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		if started.Add(1) == 3 {
			startedOnce.Do(func() { close(allStarted) })
		}
		select {
		case <-allStarted:
		case <-request.Context().Done():
			return
		}
		if request.URL.Path == "/v25.0/"+metaLifecycleTestBusinessID+"/owned_pages" {
			writer.Header().Set("Content-Type", "application/json")
			writer.WriteHeader(http.StatusForbidden)
			_, _ = writer.Write([]byte(`{"error":{"type":"OAuthException","code":200,"error_subcode":0}}`))
			return
		}
		<-request.Context().Done()
	}))
	defer server.Close()

	ctx, cancel := context.WithTimeout(t.Context(), 2*time.Second)
	defer cancel()
	app := newMetaLifecycleGraphApp(t, server)
	_, _, err := app.discoverMetaMessengerSystemUserInventory(
		ctx,
		"system-user-token",
		metaMessengerTokenInspection{
			AppID: metaLifecycleTestAppID, Type: metaMessengerTokenKindSystemUser,
			UserID:                    metaLifecycleTestUserID,
			Scopes:                    append([]string(nil), metaMessengerSystemUserRequiredScopes...),
			BusinessEdgeProofRequired: true,
			CheckedAt:                 time.Now().UTC(),
		},
		metaMessengerPlatformUser{
			UserID: metaLifecycleTestUserID, TokenKind: metaMessengerTokenKindSystemUser,
			ClientBusinessID: metaLifecycleTestBusinessID,
		},
	)
	require.Error(t, err)
	var staged *metaMessengerRevalidationError
	require.ErrorAs(t, err, &staged)
	assert.Equal(t, metaMessengerRevalidationStageOwnedPages, staged.Stage)
	var provider *metaMessengerProviderError
	require.ErrorAs(t, err, &provider)
	assert.Equal(t, http.StatusForbidden, provider.StatusCode)
	assert.Equal(t, 200, provider.Code)
	assert.Equal(t, "Meta Messenger Page revalidation failed at owned_pages", err.Error())
	assert.Equal(t, int32(3), started.Load())
}

func stringSetValues(values map[string]struct{}) []string {
	result := make([]string, 0, len(values))
	for value := range values {
		result = append(result, value)
	}
	return result
}

func TestMetaMessengerSystemUserSelectionUsesFreshAuthorityToken(t *testing.T) {
	var paths []string
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		writer.Header().Set("Content-Type", "application/json")
		paths = append(paths, request.URL.Path)
		require.Equal(t, "Bearer system-user-token", request.Header.Get("Authorization"))
		mac := hmac.New(sha256.New, []byte(metaLifecycleTestAppSecret))
		_, _ = mac.Write([]byte("system-user-token"))
		assert.Equal(t, hex.EncodeToString(mac.Sum(nil)), request.URL.Query().Get("appsecret_proof"))
		assert.Empty(t, request.URL.Query().Get("access_token"))
		switch request.URL.Path {
		case "/v25.0/" + metaLifecycleTestUserID + "/assigned_pages":
			assert.Equal(t, "id,name,tasks", request.URL.Query().Get("fields"))
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Assigned Page","tasks":["MESSAGING","MODERATE"],"access_token":"unusable-assigned-token"}]}`))
		case "/v25.0/" + metaLifecycleTestUserID + "/accounts":
			assert.Equal(t, "id,name,tasks,access_token", request.URL.Query().Get("fields"))
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Account Page","tasks":["MESSAGING","MODERATE"],"access_token":"fresh-page-token"}]}`))
		case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Owned Page"}]}`))
		default:
			http.Error(writer, "unexpected", http.StatusNotFound)
		}
	}))
	defer server.Close()

	app := newMetaLifecycleGraphApp(t, server)
	inspection := metaMessengerTokenInspection{
		AppID: metaLifecycleTestAppID, Type: metaMessengerTokenKindSystemUser,
		UserID: metaLifecycleTestUserID, Scopes: append([]string(nil), metaMessengerRequiredScopes...),
		CheckedAt: time.Now().UTC(),
	}
	selected := metaMessengerStoredPage{metaMessengerPageSummary: metaMessengerPageSummary{
		BusinessID: metaLifecycleTestBusinessID,
		PageID:     metaLifecycleTestPageID,
		Ownership:  metaMessengerOwnershipOwned,
		Selectable: true,
	}}

	fresh, err := app.revalidateMetaMessengerOwnedPage(
		context.Background(),
		uuid.Nil,
		"system-user-token",
		inspection,
		metaMessengerPlatformUser{
			UserID: metaLifecycleTestUserID, TokenKind: metaMessengerTokenKindSystemUser,
			ClientBusinessID: metaLifecycleTestBusinessID,
		},
		selected,
	)
	require.NoError(t, err)
	plain, decryptErr := appcrypto.Decrypt(fresh.EncryptedPageToken, metaLifecycleTestEncryptionKey)
	require.NoError(t, decryptErr)
	assert.Equal(t, "fresh-page-token", plain)
	assert.Equal(t, "Owned Page", fresh.PageName)
	assert.Equal(t, []string{
		"/v25.0/" + metaLifecycleTestUserID + "/assigned_pages",
		"/v25.0/" + metaLifecycleTestUserID + "/accounts",
		"/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages",
	}, paths)
}

func TestMetaMessengerSystemUserPageBindingUsesActualPageToken(t *testing.T) {
	for _, testCase := range []struct {
		name           string
		debugAppID     string
		debugType      string
		debugUserID    string
		debugProfileID string
		wantStage      metaMessengerRevalidationStage
		wantError      bool
	}{
		{
			name:           "profile ID binds exact Page while user ID remains authority",
			debugUserID:    metaLifecycleTestUserID,
			debugProfileID: metaLifecycleTestPageID,
		},
		{
			name:        "user ID fallback binds exact Page when profile ID is absent",
			debugUserID: metaLifecycleTestPageID,
		},
		{
			name:           "different profile ID fails even when user ID matches Page",
			debugUserID:    metaLifecycleTestPageID,
			debugProfileID: "700000000000099",
			wantError:      true,
			wantStage:      metaMessengerRevalidationStagePageTokenIdentity,
		},
		{
			name:        "authority user ID cannot bind Page when profile ID is absent",
			debugUserID: metaLifecycleTestUserID,
			wantError:   true,
			wantStage:   metaMessengerRevalidationStagePageTokenIdentity,
		},
		{
			name:           "wrong token kind",
			debugType:      "SYSTEM_USER",
			debugUserID:    metaLifecycleTestUserID,
			debugProfileID: metaLifecycleTestPageID,
			wantError:      true,
			wantStage:      metaMessengerRevalidationStagePageTokenInspection,
		},
		{
			name:           "different app",
			debugAppID:     "100000000000099",
			debugUserID:    metaLifecycleTestUserID,
			debugProfileID: metaLifecycleTestPageID,
			wantError:      true,
			wantStage:      metaMessengerRevalidationStagePageTokenInspection,
		},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			debugAppID := testCase.debugAppID
			if debugAppID == "" {
				debugAppID = metaLifecycleTestAppID
			}
			debugType := testCase.debugType
			if debugType == "" {
				debugType = "PAGE"
			}
			var paths []string
			server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
				paths = append(paths, request.URL.Path)
				writer.Header().Set("Content-Type", "application/json")
				if request.URL.Path != "/v25.0/debug_token" {
					http.Error(writer, "unexpected", http.StatusNotFound)
					return
				}
				require.Equal(t, "Bearer "+metaLifecycleTestAppID+"|"+metaLifecycleTestAppSecret, request.Header.Get("Authorization"))
				require.Equal(t, "page-access-token", request.URL.Query().Get("input_token"))
				data := map[string]any{
					"app_id": debugAppID, "type": debugType,
					"user_id": testCase.debugUserID, "is_valid": true,
				}
				if testCase.debugProfileID != "" {
					data["profile_id"] = testCase.debugProfileID
				}
				_ = json.NewEncoder(writer).Encode(map[string]any{"data": data})
			}))
			defer server.Close()

			app := newMetaLifecycleGraphApp(t, server)
			inspection, pageName, err := app.bindMetaMessengerPageToken(
				context.Background(),
				metaLifecycleTestPageID,
				"page-access-token",
				metaMessengerTokenInspection{
					AppID: metaLifecycleTestAppID,
					Type:  metaMessengerTokenKindSystemUser,
				},
			)
			if testCase.wantError {
				require.Error(t, err)
				assert.Empty(t, pageName)
				assert.Equal(t, []string{"/v25.0/debug_token"}, paths)
				assert.Equal(t, testCase.wantStage, metaMessengerPageBindingStage(err))
				var staged *metaMessengerRevalidationError
				require.True(t, errors.As(err, &staged))
				assert.Equal(t, testCase.wantStage, staged.Stage)
				return
			}
			require.NoError(t, err)
			assert.Empty(t, pageName)
			assert.Equal(t, metaLifecycleTestAppID, inspection.AppID)
			assert.Equal(t, "PAGE", inspection.Type)
			assert.Equal(t, testCase.debugUserID, inspection.UserID)
			assert.Equal(t, testCase.debugProfileID, inspection.ProfileID)
			assert.False(t, inspection.CheckedAt.IsZero())
			assert.Equal(t, []string{"/v25.0/debug_token"}, paths)
		})
	}
}

func TestMetaMessengerSystemUserSelectionRejectsInvalidAssignment(t *testing.T) {
	for _, testCase := range []struct {
		name             string
		assignedResponse string
		accountsResponse string
		expectedStage    metaMessengerRevalidationStage
	}{
		{
			name:             "wrong Page",
			assignedResponse: `{"data":[{"id":"700000000000099","name":"Wrong Page","tasks":["MESSAGING","MODERATE"]}]}`,
			expectedStage:    metaMessengerRevalidationStageAssignedPages,
		},
		{
			name:             "missing messaging task",
			assignedResponse: `{"data":[{"id":"700000000000001","name":"Assigned Page","tasks":["MODERATE"]}]}`,
			expectedStage:    metaMessengerRevalidationStageFinalPredicates,
		},
		{
			name:             "Page absent from accounts",
			assignedResponse: `{"data":[{"id":"700000000000001","name":"Assigned Page","tasks":["MESSAGING","MODERATE"]}]}`,
			accountsResponse: `{"data":[]}`,
			expectedStage:    metaMessengerRevalidationStagePageAccounts,
		},
		{
			name:             "Page token missing from accounts",
			assignedResponse: `{"data":[{"id":"700000000000001","name":"Assigned Page","tasks":["MESSAGING","MODERATE"]}]}`,
			accountsResponse: `{"data":[{"id":"700000000000001","name":"Account Page","tasks":["MESSAGING","MODERATE"]}]}`,
			expectedStage:    metaMessengerRevalidationStagePageAccounts,
		},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
				writer.Header().Set("Content-Type", "application/json")
				switch request.URL.Path {
				case "/v25.0/" + metaLifecycleTestUserID + "/assigned_pages":
					_, _ = writer.Write([]byte(testCase.assignedResponse))
				case "/v25.0/" + metaLifecycleTestUserID + "/accounts":
					response := testCase.accountsResponse
					if response == "" {
						response = `{"data":[{"id":"700000000000001","name":"Account Page","tasks":["MESSAGING","MODERATE"],"access_token":"page-access-token"}]}`
					}
					_, _ = writer.Write([]byte(response))
				case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
					_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Owned Page"}]}`))
				default:
					http.Error(writer, "unexpected", http.StatusNotFound)
				}
			}))
			defer server.Close()

			app := newMetaLifecycleGraphApp(t, server)
			fresh, err := app.revalidateMetaMessengerOwnedPage(
				context.Background(),
				uuid.Nil,
				"system-user-token",
				metaMessengerTokenInspection{
					AppID: metaLifecycleTestAppID, Type: metaMessengerTokenKindSystemUser,
					UserID: metaLifecycleTestUserID, Scopes: append([]string(nil), metaMessengerRequiredScopes...),
					CheckedAt: time.Now().UTC(),
				},
				metaMessengerPlatformUser{
					UserID: metaLifecycleTestUserID, TokenKind: metaMessengerTokenKindSystemUser,
					ClientBusinessID: metaLifecycleTestBusinessID,
				},
				metaMessengerStoredPage{metaMessengerPageSummary: metaMessengerPageSummary{
					BusinessID: metaLifecycleTestBusinessID,
					PageID:     metaLifecycleTestPageID,
					Ownership:  metaMessengerOwnershipOwned,
					Selectable: true,
				}},
			)
			require.Error(t, err)
			assert.Empty(t, fresh.EncryptedPageToken)
			var staged *metaMessengerRevalidationError
			require.True(t, errors.As(err, &staged))
			assert.Equal(t, testCase.expectedStage, staged.Stage)
		})
	}
}

func TestMetaMessengerApprovalVerifiesSubscriptionOnce(t *testing.T) {
	const unavailable = "ReReply could not verify this Page. Check its connection before trying activation again."
	for _, tc := range []struct {
		name         string
		subscription int
		allowed      bool
		transient    bool
	}{
		{"system_user", 1, true, false},
		{"duplicate_would_time_out", 1, true, false},
		{"subscription_timeout", 1, false, true},
		{"subscription_deadline", 1, false, true},
		{"ownership_timeout", 0, false, true},
		{"subscription_denied", 1, false, false},
		{"subscription_missing", 1, false, false},
		{"wrong_field", 1, false, false},
		{"wrong_app", 1, false, false},
		{"assignment_removed", 0, false, false},
		{"credential_replaced", 0, false, false},
		{"development_user", 1, true, false},
		{"development_timeout", 1, false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			started := time.Now().UTC()
			snapshot := metaMessengerRevalidationSnapshot{
				OrganizationID: uuid.New(),
				AuthorityToken: "fixture-authority",
				PageToken:      "fixture-page",
			}
			snapshot.OAuth.ID, snapshot.OAuth.Version = uuid.New(), 3
			snapshot.Webhook.ID, snapshot.Webhook.Version = uuid.New(), 5
			snapshot.Account.ExternalAccountID = metaLifecycleTestPageID
			metadata := models.JSONB{
				"meta_platform_app_id":                 metaLifecycleTestAppID,
				"meta_authorizing_user_id":             metaLifecycleTestUserID,
				"meta_business_id":                     metaLifecycleTestBusinessID,
				"meta_granted_scopes":                  append([]string(nil), metaMessengerSystemUserRequiredScopes...),
				"meta_ownership_checked_at":            started.Format(time.RFC3339Nano),
				metaMessengerAuthorizationTokenKindKey: metaMessengerTokenKindSystemUser,
			}
			development := strings.HasPrefix(tc.name, "development_")
			if development {
				metadata[metaMessengerAuthorizationTokenKindKey] = metaMessengerTokenKindUser
				metadata["meta_granted_scopes"] = append([]string(nil), metaMessengerRequiredScopes...)
			} else {
				setMetaMessengerBusinessAuthorityEvidence(
					metadata, metaLifecycleTestAppID, metaLifecycleTestUserID, metaLifecycleTestBusinessID,
					metaLifecycleTestPageID, started, snapshot.OAuth.ID, snapshot.OAuth.Version,
				)
			}
			snapshot.Account.Metadata = metadata
			if tc.name == "credential_replaced" {
				snapshot.OAuth.Version++
			}

			var calls []string
			var subscriptions int
			app := newMetaMessengerInventoryTransportApp(func(req *http.Request) (*http.Response, error) {
				require.Equal(t, http.MethodGet, req.Method)
				path := strings.TrimPrefix(req.URL.Path, "/v25.0/")
				calls = append(calls, path)
				status := http.StatusOK
				var body string
				switch path {
				case "debug_token":
					switch req.URL.Query().Get("input_token") {
					case snapshot.AuthorityToken:
						body = `{"data":{"is_valid":true,"app_id":"100000000000001","type":"SYSTEM_USER","user_id":"900000000000001","scopes":["public_profile","pages_show_list","pages_manage_metadata","pages_messaging"]}}`
					case snapshot.PageToken:
						body = `{"data":{"is_valid":true,"app_id":"100000000000001","type":"PAGE","user_id":"700000000000001"}}`
					default:
						t.Fatal("unexpected inspection")
					}
				case "me":
					body = `{"id":"900000000000001","client_business_id":"200000000000001"}`
				case metaLifecycleTestUserID + "/assigned_pages":
					body = `{"data":[{"id":"700000000000001","name":"Review","tasks":["MESSAGING","MODERATE"]}]}`
					if tc.name == "assignment_removed" {
						body = `{"data":[]}`
					}
				case metaLifecycleTestUserID + "/accounts":
					body = `{"data":[{"id":"700000000000001","name":"Review","access_token":"fixture-page"}]}`
				case metaLifecycleTestBusinessID + "/owned_pages":
					body = `{"data":[{"id":"700000000000001","name":"Review"}]}`
					if tc.name == "ownership_timeout" {
						status, body = http.StatusGatewayTimeout, "fixture unavailable"
					}
				case metaLifecycleTestPageID + "/subscribed_apps":
					subscriptions++
					body = `{"data":[{"id":"100000000000001","subscribed_fields":["messages"]}]}`
					switch tc.name {
					case "duplicate_would_time_out":
						if subscriptions > 1 {
							status, body = http.StatusGatewayTimeout, "fixture unavailable"
						}
					case "subscription_timeout", "development_timeout":
						status, body = http.StatusGatewayTimeout, "fixture unavailable"
					case "subscription_deadline":
						return nil, context.DeadlineExceeded
					case "subscription_denied":
						status, body = http.StatusForbidden, `{"error":{"code":200}}`
					case "subscription_missing":
						body = `{"data":[]}`
					case "wrong_field":
						body = `{"data":[{"id":"100000000000001","subscribed_fields":["feed"]}]}`
					case "wrong_app":
						body = `{"data":[{"id":"100000000000002","subscribed_fields":["messages"]}]}`
					}
				default:
					t.Fatal("unexpected Graph operation")
				}
				return &http.Response{Request: req, StatusCode: status, Body: io.NopCloser(strings.NewReader(body))}, nil
			})

			got, err := app.freshMetaMessengerSubscriptionApproval(t.Context(), snapshot)
			require.Equal(t, tc.subscription, subscriptions)
			if tc.name == "credential_replaced" {
				require.Empty(t, calls)
			}
			if tc.subscription == 1 {
				expected := []string{metaLifecycleTestPageID + "/subscribed_apps"}
				if !development {
					expected = append([]string{
						"debug_token", "me", metaLifecycleTestUserID + "/assigned_pages",
						metaLifecycleTestUserID + "/accounts", metaLifecycleTestBusinessID + "/owned_pages", "debug_token",
					}, expected...)
				}
				require.Equal(t, expected, calls)
			}
			if !tc.allowed {
				require.Error(t, err)
				require.Equal(t, metaMessengerSubscriptionApproval{}, got)
				require.Equal(t, tc.transient, err.Error() == unavailable)
				return
			}
			require.NoError(t, err)
			require.Equal(t, metaLifecycleTestPageID, got.PageID)
			require.Equal(t, snapshot.OAuth.ID, got.OAuthCredentialID)
			require.Equal(t, snapshot.OAuth.Version, got.OAuthCredentialVersion)
			require.Equal(t, snapshot.Webhook.ID, got.WebhookCredentialID)
			require.Equal(t, snapshot.Webhook.Version, got.WebhookCredentialVersion)
			require.False(t, got.CheckedAt.Before(started))
			require.Equal(t, development, got.BusinessAuthorityCheckedAt.IsZero())
		})
	}
}

func TestMetaMessengerSubscriptionRequiresExactPlatformAppAndMessages(t *testing.T) {
	for _, testCase := range []struct {
		name, response string
		wantError      bool
	}{
		{"exact", `{"data":[{"id":"100000000000001","subscribed_fields":["messages"]}]}`, false},
		{"wrong app", `{"data":[{"id":"999999999999999","subscribed_fields":["messages"]}]}`, true},
		{"wrong field", `{"data":[{"id":"100000000000001","subscribed_fields":["feed"]}]}`, true},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
				writer.Header().Set("Content-Type", "application/json")
				if request.Method == http.MethodPost {
					_, _ = writer.Write([]byte(`{"success":true}`))
					return
				}
				_, _ = writer.Write([]byte(testCase.response))
			}))
			defer server.Close()
			app := newMetaLifecycleGraphApp(t, server)
			err := app.subscribeMetaMessengerPage(context.Background(), metaLifecycleTestPageID, "page-token")
			if testCase.wantError {
				assert.Error(t, err)
			} else {
				require.NoError(t, err)
			}
		})
	}
}

func TestMetaMessengerSignedDeauthorizationRejectsTamperAndStalePayload(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)
	sign := func(issuedAt time.Time) string {
		payload, err := json.Marshal(metaMessengerSignedRequestPayload{
			Algorithm: "HMAC-SHA256", IssuedAt: issuedAt.Unix(), UserID: metaLifecycleTestUserID,
		})
		require.NoError(t, err)
		encoded := base64.RawURLEncoding.EncodeToString(payload)
		mac := hmac.New(sha256.New, []byte(metaLifecycleTestAppSecret))
		_, _ = mac.Write([]byte(encoded))
		return base64.RawURLEncoding.EncodeToString(mac.Sum(nil)) + "." + encoded
	}
	raw := sign(now)
	payload, digest, err := verifyMetaMessengerSignedRequest(raw, metaLifecycleTestAppSecret, now)
	require.NoError(t, err)
	assert.Equal(t, metaLifecycleTestUserID, payload.UserID)
	assert.NotEmpty(t, digest)
	_, _, err = verifyMetaMessengerSignedRequest(raw+"tamper", metaLifecycleTestAppSecret, now)
	assert.Error(t, err)
	_, _, err = verifyMetaMessengerSignedRequest(sign(now.Add(-11*time.Minute)), metaLifecycleTestAppSecret, now)
	assert.Error(t, err)
}

func TestMetaMessengerDeauthorizationVerifiesHMACBeforeRateLimiter(t *testing.T) {
	t.Parallel()

	var redisDials atomic.Int64
	redisClient := redis.NewClient(&redis.Options{
		Addr:       "redis.invalid:6379",
		MaxRetries: -1,
		Dialer: func(context.Context, string, string) (net.Conn, error) {
			redisDials.Add(1)
			return nil, errors.New("synthetic Redis outage")
		},
	})
	t.Cleanup(func() { _ = redisClient.Close() })
	app := &App{
		Config: &configpkg.Config{MetaMessenger: configpkg.MetaMessengerConfig{
			Enabled: true, AppID: metaLifecycleTestAppID, AppSecret: metaLifecycleTestAppSecret,
		}},
		Redis: redisClient,
		Log:   testutil.NopLogger(),
	}
	request := func(signedRequest string) *fastglue.Request {
		req := testutil.NewRequest(t)
		req.RequestCtx.Request.Header.SetMethod(fasthttp.MethodPost)
		req.RequestCtx.Request.Header.SetContentType("application/x-www-form-urlencoded")
		req.RequestCtx.Request.SetBodyString(url.Values{"signed_request": {signedRequest}}.Encode())
		return req
	}

	invalid := request("unsigned.invalid")
	require.NoError(t, app.DeauthorizeMetaMessenger(invalid))
	testutil.AssertErrorResponse(t, invalid, fasthttp.StatusBadRequest, "Invalid signed request")
	assert.Zero(t, redisDials.Load(), "unsigned traffic must not consume the authenticated rate gate")

	payload, err := json.Marshal(metaMessengerSignedRequestPayload{
		Algorithm: "HMAC-SHA256", IssuedAt: time.Now().UTC().Unix(), UserID: metaLifecycleTestUserID,
	})
	require.NoError(t, err)
	encoded := base64.RawURLEncoding.EncodeToString(payload)
	mac := hmac.New(sha256.New, []byte(metaLifecycleTestAppSecret))
	_, _ = mac.Write([]byte(encoded))
	valid := request(base64.RawURLEncoding.EncodeToString(mac.Sum(nil)) + "." + encoded)
	require.NoError(t, app.DeauthorizeMetaMessenger(valid))
	testutil.AssertErrorResponse(t, valid, fasthttp.StatusServiceUnavailable, "Deauthorization protection is unavailable")
	assert.Positive(t, redisDials.Load(), "a verified event should reach the digest-isolated rate gate")
}

func TestMetaMessengerScheduledRevalidationChecksExactPageAndSubscription(t *testing.T) {
	var subscribed atomic.Bool
	subscribed.Store(true)
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		writer.Header().Set("Content-Type", "application/json")
		switch request.URL.Path {
		case "/v25.0/debug_token":
			require.Equal(t, http.MethodGet, request.Method)
			if request.URL.Query().Get("input_token") == "page-token" {
				_, _ = writer.Write([]byte(`{"data":{"is_valid":true,"app_id":"100000000000001","type":"PAGE","user_id":"700000000000001"}}`))
				return
			}
			_, _ = writer.Write([]byte(`{"data":{"is_valid":true,"app_id":"100000000000001","type":"USER","user_id":"900000000000001","scopes":["public_profile","pages_show_list","pages_manage_metadata","pages_messaging","business_management"]}}`))
		case "/v25.0/me":
			if request.Header.Get("Authorization") == "Bearer page-token" {
				_, _ = writer.Write([]byte(`{"id":"700000000000001","name":"Owned Page"}`))
				return
			}
			_, _ = writer.Write([]byte(`{"id":"900000000000001","name":"Admin"}`))
		case "/v25.0/me/accounts":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Owned Page","tasks":["MESSAGING","MODERATE"],"access_token":"page-token"}]}`))
		case "/v25.0/200000000000001/owned_pages":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Owned Page"}]}`))
		case "/v25.0/700000000000001/subscribed_apps":
			if subscribed.Load() {
				_, _ = writer.Write([]byte(`{"data":[{"id":"100000000000001","subscribed_fields":["messages"]}]}`))
			} else {
				_, _ = writer.Write([]byte(`{"data":[]}`))
			}
		default:
			http.Error(writer, "unexpected", http.StatusNotFound)
		}
	}))
	defer server.Close()
	app := newMetaLifecycleGraphApp(t, server)
	future := time.Now().UTC().Add(time.Hour)
	snapshot := metaMessengerRevalidationSnapshot{
		Account: models.ChannelAccount{
			ExternalAccountID: metaLifecycleTestPageID,
			Metadata: models.JSONB{
				"meta_authorizing_user_id":             metaLifecycleTestUserID,
				"meta_business_id":                     metaLifecycleTestBusinessID,
				metaMessengerAuthorizationTokenKindKey: metaMessengerTokenKindUser,
			},
		},
		OAuth:          models.ChannelCredential{ExpiresAt: &future},
		AuthorityToken: "user-token",
		PageToken:      "page-token",
	}
	outcome, reason, businessAuthorityVerified := app.checkMetaMessengerOwnership(context.Background(), snapshot)
	assert.Empty(t, outcome)
	assert.Equal(t, "scheduled_graph_revalidation", reason)
	assert.True(t, businessAuthorityVerified)

	subscribed.Store(false)
	outcome, reason, businessAuthorityVerified = app.checkMetaMessengerOwnership(context.Background(), snapshot)
	assert.Equal(t, metaregistry.OwnershipStale, outcome)
	assert.Equal(t, "messages_subscription_missing", reason)
	assert.False(t, businessAuthorityVerified)
}

func TestMetaMessengerScheduledRevalidationRejectsTokenKindDrift(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		writer.Header().Set("Content-Type", "application/json")
		switch request.URL.Path {
		case "/v25.0/debug_token":
			_, _ = writer.Write([]byte(`{"data":{"is_valid":true,"app_id":"100000000000001","type":"USER","user_id":"900000000000001","scopes":["public_profile","pages_show_list","pages_manage_metadata","pages_messaging","business_management"]}}`))
		default:
			http.Error(writer, "unexpected", http.StatusNotFound)
		}
	}))
	defer server.Close()
	app := newMetaLifecycleGraphApp(t, server)
	future := time.Now().UTC().Add(time.Hour)
	snapshot := metaMessengerRevalidationSnapshot{
		Account: models.ChannelAccount{
			ExternalAccountID: metaLifecycleTestPageID,
			Metadata: models.JSONB{
				"meta_authorizing_user_id":             metaLifecycleTestUserID,
				"meta_business_id":                     metaLifecycleTestBusinessID,
				metaMessengerAuthorizationTokenKindKey: metaMessengerTokenKindSystemUser,
			},
		},
		OAuth:          models.ChannelCredential{ExpiresAt: &future},
		AuthorityToken: "changed-user-token",
		PageToken:      "page-token",
	}
	outcome, reason, businessAuthorityVerified := app.checkMetaMessengerOwnership(t.Context(), snapshot)
	assert.Equal(t, metaregistry.OwnershipRevoked, outcome)
	assert.Equal(t, "authorization_token_kind_changed", reason)
	assert.False(t, businessAuthorityVerified)
}

func TestMetaMessengerScheduledRevalidationRejectsStaleLiteralBusinessScope(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		writer.Header().Set("Content-Type", "application/json")
		switch request.URL.Path {
		case "/v25.0/debug_token":
			_, _ = writer.Write([]byte(`{"data":{"is_valid":true,"app_id":"100000000000001","type":"SYSTEM_USER","user_id":"900000000000001","scopes":["public_profile","pages_show_list","pages_manage_metadata","pages_messaging"]}}`))
		default:
			http.Error(writer, "unexpected", http.StatusNotFound)
		}
	}))
	defer server.Close()
	app := newMetaLifecycleGraphApp(t, server)
	future := time.Now().UTC().Add(time.Hour)
	snapshot := metaMessengerRevalidationSnapshot{
		Account: models.ChannelAccount{
			ExternalAccountID: metaLifecycleTestPageID,
			Metadata: models.JSONB{
				"meta_authorizing_user_id":             metaLifecycleTestUserID,
				"meta_business_id":                     metaLifecycleTestBusinessID,
				"meta_granted_scopes":                  append([]string(nil), metaMessengerRequiredScopes...),
				metaMessengerAuthorizationTokenKindKey: metaMessengerTokenKindSystemUser,
			},
		},
		OAuth:          models.ChannelCredential{ExpiresAt: &future},
		AuthorityToken: "system-user-token-without-business-scope",
		PageToken:      "page-token",
	}
	outcome, reason, businessAuthorityVerified := app.checkMetaMessengerOwnership(t.Context(), snapshot)
	assert.Equal(t, metaregistry.OwnershipStale, outcome)
	assert.Equal(t, "business_authority_contract_changed", reason)
	assert.False(t, businessAuthorityVerified)
}

func TestMetaMessengerRuntimeAllowlistBlocksEveryLeaseAndSchedulerQuarantinesWithoutGraph(t *testing.T) {
	db := testutil.SetupTestDB(t)
	pilot := testutil.CreateTestOrganization(t, db)
	removed := testutil.CreateTestOrganization(t, db)
	fixture := createMetaRegistryFixture(
		t, db, removed.ID, models.ChannelMessenger, "780000000000120",
	)
	accountConfig := cloneJSONB(fixture.account.Config)
	accountConfig["outbound_enabled"] = true
	accountConfig["ai_reply_enabled"] = true
	require.NoError(t, db.Model(&models.ChannelAccount{}).
		Where("id = ? AND organization_id = ?", fixture.account.ID, removed.ID).
		Update("config", accountConfig).Error)

	app := metaRegistryTestApp(db, removed.ID)
	app.Config.MetaMessenger.AllowedOrganizationIDs = pilot.ID.String()
	for _, purpose := range []string{
		metaregistry.ResolvePurposeInbound,
		metaregistry.ResolvePurposeOutbound,
		metaregistry.ResolvePurposeWorker,
		metaregistry.ResolvePurposeHealth,
	} {
		t.Run(purpose, func(t *testing.T) {
			_, err := app.loadMetaRegistryBinding(metaregistry.ResolveRequest{
				Channel: models.ChannelMessenger, ExternalAccountID: fixture.account.ExternalAccountID,
				Purpose: purpose,
			}, time.Now().UTC())
			require.ErrorIs(t, err, metaregistry.ErrStaleBinding)
		})
	}

	var graphCalls atomic.Int64
	app.HTTPClient = &http.Client{Transport: metaMessengerRoundTripFunc(func(*http.Request) (*http.Response, error) {
		graphCalls.Add(1)
		return nil, errors.New("Graph must not be called for a removed pilot workspace")
	})}
	app.revalidateOneMetaMessengerBinding(
		t.Context(), removed.ID, fixture.account.ID, time.Now().UTC(),
	)
	assert.Zero(t, graphCalls.Load())

	var quarantined models.ChannelAccount
	require.NoError(t, db.First(&quarantined, "id = ?", fixture.account.ID).Error)
	assert.Equal(t, models.ChannelAccountStatusDegraded, quarantined.Status)
	assert.False(t, boolConfigValue(quarantined.Config, "outbound_enabled"))
	assert.False(t, boolConfigValue(quarantined.Config, "ai_reply_enabled"))
	assert.Equal(t, metaregistry.OwnershipStale, stringConfigValue(quarantined.Metadata, "meta_ownership_state"))
	assert.Equal(t, "organization_removed_from_runtime_allowlist", stringConfigValue(quarantined.Metadata, "meta_ownership_reason"))
}

func TestMetaMessengerApprovalRechecksExactMessagesSubscription(t *testing.T) {
	db := testutil.SetupTestDB(t)
	organization := testutil.CreateTestOrganization(t, db)
	fixture := createMetaRegistryFixture(
		t, db, organization.ID, models.ChannelMessenger, metaLifecycleTestPageID,
	)
	now := time.Now().UTC().Truncate(time.Microsecond)
	metadata := cloneJSONB(fixture.account.Metadata)
	metadata["meta_platform_app_id"] = "123"
	metadata["meta_authorizing_user_id"] = metaLifecycleTestUserID
	metadata["meta_business_id"] = metaLifecycleTestBusinessID
	metadata["meta_subscription_state"] = "verified"
	metadata["meta_activation_state"] = "awaiting_admin_approval"
	metadata["meta_health_checked_at"] = now.Format(time.RFC3339Nano)
	metadata["meta_health_oauth_credential_id"] = fixture.oauth.ID.String()
	metadata["meta_health_oauth_version"] = fixture.oauth.Version
	metadata["meta_health_webhook_credential_id"] = fixture.webhook.ID.String()
	metadata["meta_health_webhook_version"] = fixture.webhook.Version
	configJSON := cloneJSONB(fixture.account.Config)
	configJSON["outbound_enabled"] = false
	configJSON["ai_reply_enabled"] = false
	require.NoError(t, db.Model(&models.ChannelAccount{}).Where("id = ?", fixture.account.ID).Updates(map[string]any{
		"status": models.ChannelAccountStatusPending, "config": configJSON, "metadata": metadata,
		"last_health_check_at": now, "last_error": "",
	}).Error)

	var subscribed atomic.Bool
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		writer.Header().Set("Content-Type", "application/json")
		switch request.URL.Path {
		case "/v25.0/debug_token":
			if request.URL.Query().Get("input_token") == "provider-token-"+metaLifecycleTestPageID {
				_, _ = writer.Write([]byte(`{"data":{"is_valid":true,"app_id":"123","type":"PAGE","user_id":"700000000000001"}}`))
				return
			}
			_, _ = writer.Write([]byte(`{"data":{"is_valid":true,"app_id":"123","type":"SYSTEM_USER","user_id":"900000000000001","scopes":["public_profile","pages_show_list","pages_manage_metadata","pages_messaging","business_management"]}}`))
		case "/v25.0/me":
			if request.Header.Get("Authorization") == "Bearer provider-token-"+metaLifecycleTestPageID {
				_, _ = writer.Write([]byte(`{"id":"700000000000001","name":"Review Page"}`))
				return
			}
			_, _ = writer.Write([]byte(`{"id":"900000000000001","client_business_id":"200000000000001"}`))
		case "/v25.0/" + metaLifecycleTestUserID + "/assigned_pages":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Review Page","tasks":["MESSAGING","MODERATE"]}]}`))
		case "/v25.0/" + metaLifecycleTestUserID + "/accounts":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Review Page","access_token":"provider-token-700000000000001"}]}`))
		case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000001","name":"Review Page"}]}`))
		case "/v25.0/" + metaLifecycleTestPageID + "/subscribed_apps":
			field := "feed"
			if subscribed.Load() {
				field = "messages"
			}
			_, _ = writer.Write([]byte(`{"data":[{"id":"123","subscribed_fields":["` + field + `"]}]}`))
		default:
			http.Error(writer, "unexpected", http.StatusNotFound)
		}
	}))
	defer server.Close()
	app := metaRegistryTestApp(db, organization.ID)
	app.Config.MetaRegistry.Enabled = true
	app.Config.MetaMessenger.Enabled = true
	app.Config.MetaMessenger.ConfigID = "456"
	app.Config.MetaMessenger.AppSecret = metaLifecycleTestAppSecret
	app.Config.MetaMessenger.GraphAPIVersion = "v25.0"
	app.Config.MetaMessenger.GraphBaseURL = "https://graph.meta.test"
	app.Config.MetaMessenger.ReReplyBaseURL = "https://app.example.test"
	app.Config.MetaMessenger.RelayBaseURL = "https://relay.example.test"
	app.HTTPClient = testutil.NewHTTPSRewriteClient(t, map[string]*httptest.Server{
		"https://graph.meta.test": server,
	})

	snapshot, err := app.loadMetaMessengerRevalidationSnapshot(
		organization.ID, fixture.account.ID, now,
	)
	require.NoError(t, err)
	_, err = app.freshMetaMessengerSubscriptionApproval(t.Context(), snapshot)
	require.Error(t, err, "a removed messages subscription must stop approval")
	var pending models.ChannelAccount
	require.NoError(t, db.First(&pending, "id = ?", fixture.account.ID).Error)
	assert.Equal(t, models.ChannelAccountStatusPending, pending.Status)
	assert.False(t, boolConfigValue(pending.Config, "outbound_enabled"))
	assert.False(t, boolConfigValue(pending.Config, "ai_reply_enabled"))

	subscribed.Store(true)
	evidence, err := app.freshMetaMessengerSubscriptionApproval(t.Context(), snapshot)
	require.NoError(t, err)
	activated, err := app.activateMetaMessengerAccount(
		organization.ID, fixture.userID, fixture.account.ID,
		time.Now, evidence,
	)
	require.NoError(t, err)
	assert.Equal(t, models.ChannelAccountStatusActive, activated.Status)
	assert.True(t, boolConfigValue(activated.Config, "outbound_enabled"))
	assert.False(t, boolConfigValue(activated.Config, "ai_reply_enabled"))
}

func TestMetaMessengerBISUApprovalRechecksExactAuthorityEdges(t *testing.T) {
	const approvalPageID = "700000000000109"
	db := testutil.SetupTestDB(t)
	organization := testutil.CreateTestOrganization(t, db)
	fixture := createMetaRegistryFixture(
		t, db, organization.ID, models.ChannelMessenger, approvalPageID,
	)
	now := time.Now().UTC().Truncate(time.Microsecond)
	metadata := cloneJSONB(fixture.account.Metadata)
	metadata["meta_platform_app_id"] = "123"
	metadata["meta_authorizing_user_id"] = metaLifecycleTestUserID
	metadata["meta_business_id"] = metaLifecycleTestBusinessID
	metadata[metaMessengerAuthorizationTokenKindKey] = metaMessengerTokenKindSystemUser
	metadata["meta_granted_scopes"] = append([]string(nil), metaMessengerSystemUserRequiredScopes...)
	metadata["meta_ownership_checked_at"] = now.Format(time.RFC3339Nano)
	metadata["meta_subscription_state"] = "verified"
	metadata["meta_activation_state"] = "awaiting_admin_approval"
	metadata["meta_health_checked_at"] = now.Format(time.RFC3339Nano)
	metadata["meta_health_oauth_credential_id"] = fixture.oauth.ID.String()
	metadata["meta_health_oauth_version"] = fixture.oauth.Version
	metadata["meta_health_webhook_credential_id"] = fixture.webhook.ID.String()
	metadata["meta_health_webhook_version"] = fixture.webhook.Version
	setMetaMessengerBusinessAuthorityEvidence(
		metadata,
		"123",
		metaLifecycleTestUserID,
		metaLifecycleTestBusinessID,
		approvalPageID,
		now,
		fixture.oauth.ID,
		fixture.oauth.Version,
	)
	configJSON := cloneJSONB(fixture.account.Config)
	configJSON["outbound_enabled"] = false
	configJSON["ai_reply_enabled"] = false
	require.NoError(t, db.Model(&models.ChannelAccount{}).Where("id = ?", fixture.account.ID).Updates(map[string]any{
		"status": models.ChannelAccountStatusPending, "config": configJSON, "metadata": metadata,
		"last_health_check_at": now, "last_error": "",
	}).Error)

	var authorityPresent atomic.Bool
	authorityPresent.Store(true)
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		writer.Header().Set("Content-Type", "application/json")
		switch request.URL.Path {
		case "/v25.0/debug_token":
			if request.URL.Query().Get("input_token") == "provider-token-"+approvalPageID {
				_, _ = writer.Write([]byte(`{"data":{"is_valid":true,"app_id":"123","type":"PAGE","user_id":"700000000000109"}}`))
				return
			}
			_, _ = writer.Write([]byte(`{"data":{"is_valid":true,"app_id":"123","type":"SYSTEM_USER","user_id":"900000000000001","scopes":["public_profile","pages_show_list","pages_manage_metadata","pages_messaging"]}}`))
		case "/v25.0/me":
			if request.Header.Get("Authorization") == "Bearer provider-token-"+approvalPageID {
				_, _ = writer.Write([]byte(`{"id":"700000000000109","name":"Review Page"}`))
				return
			}
			_, _ = writer.Write([]byte(`{"id":"900000000000001","client_business_id":"200000000000001"}`))
		case "/v25.0/" + metaLifecycleTestUserID + "/assigned_pages":
			if authorityPresent.Load() {
				_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000109","name":"Review Page","tasks":["MESSAGING","MODERATE"]}]}`))
			} else {
				_, _ = writer.Write([]byte(`{"data":[]}`))
			}
		case "/v25.0/" + metaLifecycleTestUserID + "/accounts":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000109","name":"Review Page","access_token":"provider-token-700000000000109"}]}`))
		case "/v25.0/" + metaLifecycleTestBusinessID + "/owned_pages":
			_, _ = writer.Write([]byte(`{"data":[{"id":"700000000000109","name":"Review Page"}]}`))
		case "/v25.0/" + approvalPageID + "/subscribed_apps":
			_, _ = writer.Write([]byte(`{"data":[{"id":"123","subscribed_fields":["messages"]}]}`))
		default:
			http.Error(writer, "unexpected", http.StatusNotFound)
		}
	}))
	defer server.Close()
	app := metaRegistryTestApp(db, organization.ID)
	app.Config.MetaRegistry.Enabled = true
	app.Config.MetaMessenger.Enabled = true
	app.Config.MetaMessenger.ConfigID = "456"
	app.Config.MetaMessenger.AppSecret = metaLifecycleTestAppSecret
	app.Config.MetaMessenger.GraphAPIVersion = "v25.0"
	app.Config.MetaMessenger.GraphBaseURL = "https://graph.meta.test"
	app.Config.MetaMessenger.ReReplyBaseURL = "https://app.example.test"
	app.Config.MetaMessenger.RelayBaseURL = "https://relay.example.test"
	app.HTTPClient = testutil.NewHTTPSRewriteClient(t, map[string]*httptest.Server{
		"https://graph.meta.test": server,
	})

	snapshot, err := app.loadMetaMessengerRevalidationSnapshot(
		organization.ID, fixture.account.ID, now,
	)
	require.NoError(t, err)
	evidence, err := app.freshMetaMessengerSubscriptionApproval(t.Context(), snapshot)
	require.NoError(t, err)
	assert.False(t, evidence.BusinessAuthorityCheckedAt.IsZero())

	authorityPresent.Store(false)
	_, err = app.freshMetaMessengerSubscriptionApproval(t.Context(), snapshot)
	require.Error(t, err, "removing the exact BISU Page assignment must block approval")
	var pending models.ChannelAccount
	require.NoError(t, db.First(&pending, "id = ?", fixture.account.ID).Error)
	assert.Equal(t, models.ChannelAccountStatusPending, pending.Status)
	assert.False(t, boolConfigValue(pending.Config, "outbound_enabled"))
	assert.False(t, boolConfigValue(pending.Config, "ai_reply_enabled"))
}

func TestClassifyMetaMessengerRevalidationError(t *testing.T) {
	for _, testCase := range []struct {
		name, wantOutcome, wantReason string
		err                           error
	}{
		{"revoked token", metaregistry.OwnershipRevoked, "provider_authorization_revoked", &metaMessengerProviderError{StatusCode: 401}},
		{"provider throttle", "transient", "provider_temporarily_unavailable", &metaMessengerProviderError{StatusCode: 429}},
		{"provider outage", "transient", "provider_temporarily_unavailable", &metaMessengerProviderError{StatusCode: 503}},
		{"transport", "transient", "provider_revalidation_failed", errors.New("network unavailable")},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			outcome, reason := classifyMetaMessengerRevalidationError(testCase.err)
			assert.Equal(t, testCase.wantOutcome, outcome)
			assert.Equal(t, testCase.wantReason, reason)
		})
	}
}

func TestMetaMessengerDeauthorizationPartialFailureRetriesIdempotently(t *testing.T) {
	targets := []metaDeauthorizationTarget{
		{OrganizationID: uuid.New(), AccountID: uuid.New()},
		{OrganizationID: uuid.New(), AccountID: uuid.New()},
	}
	revoked := map[uuid.UUID]bool{}
	failFirst := true
	revoke := func(target metaDeauthorizationTarget) (bool, error) {
		if target.AccountID == targets[0].AccountID && failFirst {
			return false, errors.New("synthetic tenant mutation failure")
		}
		if revoked[target.AccountID] {
			return false, nil
		}
		revoked[target.AccountID] = true
		return true, nil
	}

	applied, err := processMetaDeauthorizationTargets(targets, revoke)
	require.Error(t, err)
	assert.Equal(t, 1, applied)
	assert.False(t, revoked[targets[0].AccountID])
	assert.True(t, revoked[targets[1].AccountID], "a failed earlier target must not starve later tenants")

	failFirst = false
	applied, err = processMetaDeauthorizationTargets(targets, revoke)
	require.NoError(t, err)
	assert.Equal(t, 1, applied, "the already-revoked target must not be mutated twice")
	assert.True(t, revoked[targets[0].AccountID])
	assert.True(t, revoked[targets[1].AccountID])
}

func TestMetaMessengerDeauthorizationJournalResumesStaleRetryAndCleansUpBoundedly(t *testing.T) {
	db := testutil.SetupTestDB(t)
	app := &App{DB: db, Log: testutil.NopLogger()}
	now := time.Now().UTC().Truncate(time.Second)
	payload := metaMessengerSignedRequestPayload{
		Algorithm: "HMAC-SHA256", IssuedAt: now.Unix(), UserID: metaLifecycleTestUserID,
	}
	digest := strings.Repeat("a", sha256.Size*2)
	event, err := app.loadOrCreateMetaDeauthorizationEvent(
		digest, metaLifecycleTestAppID, payload, now,
	)
	require.NoError(t, err)
	assert.Equal(t, "verified", event.State)

	resumed, err := app.loadOrCreateMetaDeauthorizationEvent(
		digest, metaLifecycleTestAppID, payload, now.Add(15*time.Minute),
	)
	require.NoError(t, err, "an exact durable journal entry must outlive the initial freshness window")
	assert.Equal(t, event.Digest, resumed.Digest)
	lateUnjournaled, err := app.loadOrCreateMetaDeauthorizationEvent(
		strings.Repeat("b", sha256.Size*2), metaLifecycleTestAppID, payload, now.Add(15*time.Minute),
	)
	require.NoError(t, err, "a first-attempt database outage must not make an authentic retry unrecoverable")
	assert.Equal(t, "verified", lateUnjournaled.State)
	_, err = app.loadOrCreateMetaDeauthorizationEvent(
		strings.Repeat("9", sha256.Size*2), metaLifecycleTestAppID, payload,
		now.Add(metaDeauthorizationUnresolvedRetention+time.Second),
	)
	require.ErrorIs(t, err, errMetaDeauthorizationEventStale)

	require.NoError(t, app.completeMetaDeauthorizationEvent(resumed, now.Add(16*time.Minute)))
	completed, err := app.loadOrCreateMetaDeauthorizationEvent(
		digest, metaLifecycleTestAppID, payload, now.Add(20*time.Minute),
	)
	require.NoError(t, err)
	assert.Equal(t, "completed", completed.State)
	encoded, err := json.Marshal(completed)
	require.NoError(t, err)
	assert.Equal(t, `{}`, string(encoded), "journal identifiers must not reach API or log JSON")

	oldCompletedAt := now.Add(-metaDeauthorizationCompletedRetention - time.Hour)
	oldUnresolvedAt := now.Add(-metaDeauthorizationUnresolvedRetention - time.Hour)
	recentCompletedAt := now.Add(-time.Hour)
	journalFixtures := []models.MetaDeauthorizationEvent{
		{Digest: strings.Repeat("c", 64), PlatformAppID: metaLifecycleTestAppID, AuthorizingUserID: metaLifecycleTestUserID,
			IssuedAt: oldCompletedAt, VerifiedAt: oldCompletedAt, State: "completed", CompletedAt: &oldCompletedAt},
		{Digest: strings.Repeat("d", 64), PlatformAppID: metaLifecycleTestAppID, AuthorizingUserID: metaLifecycleTestUserID,
			IssuedAt: oldUnresolvedAt, VerifiedAt: oldUnresolvedAt, State: "verified"},
		{Digest: strings.Repeat("e", 64), PlatformAppID: metaLifecycleTestAppID, AuthorizingUserID: metaLifecycleTestUserID,
			IssuedAt: recentCompletedAt, VerifiedAt: recentCompletedAt, State: "completed", CompletedAt: &recentCompletedAt},
		{Digest: strings.Repeat("f", 64), PlatformAppID: metaLifecycleTestAppID, AuthorizingUserID: metaLifecycleTestUserID,
			IssuedAt: recentCompletedAt, VerifiedAt: recentCompletedAt, State: "verified"},
	}
	require.NoError(t, db.Create(&journalFixtures).Error)
	require.NoError(t, app.cleanupMetaDeauthorizationEvents(now))
	var remaining []string
	require.NoError(t, db.Model(&models.MetaDeauthorizationEvent{}).Order("digest").Pluck("digest", &remaining).Error)
	assert.NotContains(t, remaining, strings.Repeat("c", 64))
	assert.NotContains(t, remaining, strings.Repeat("d", 64))
	assert.Contains(t, remaining, strings.Repeat("e", 64))
	assert.Contains(t, remaining, strings.Repeat("f", 64))
}

func TestMetaMessengerDelayedOldDeauthorizationCannotRevokeReconnectGeneration(t *testing.T) {
	root, fixture := newMetaMessengerSubscriptionFenceFixture(t, "780000000000108")
	const reconnectBusinessID = "280000000000108"
	const reconnectAuthorizingUserID = "980000000000108"
	fixture.account.Metadata = cloneJSONB(fixture.account.Metadata)
	fixture.account.Metadata["meta_business_id"] = reconnectBusinessID
	fixture.account.Metadata["meta_authorizing_user_id"] = reconnectAuthorizingUserID
	require.NoError(t, root.DB.Model(&models.ChannelAccount{}).
		Where("id = ? AND organization_id = ?", fixture.account.ID, fixture.account.OrganizationID).
		Update("metadata", fixture.account.Metadata).Error)
	oldEventIssuedAt := time.Now().UTC().Add(-time.Second)
	result, err := func() (metaRegistryProvisionResult, error) {
		checkedAt := time.Now().UTC()
		var rotated metaRegistryProvisionResult
		err := root.WithCommittedTenantApp(fixture.account.OrganizationID, func(scoped *App) error {
			var rotateErr error
			rotated, rotateErr = scoped.rotateMetaMessengerBinding(metaMessengerRotateInput{
				AccountID: fixture.account.ID, OrganizationID: fixture.account.OrganizationID,
				UserID: fixture.userID,
				Page: metaMessengerStoredPage{
					metaMessengerPageSummary: metaMessengerPageSummary{
						BusinessID: reconnectBusinessID,
						PageID:     fixture.account.ExternalAccountID, PageName: "Reconnected Page",
					},
					OwnershipVerifiedAt: checkedAt.Add(time.Nanosecond),
				},
				Platform: metaMessengerPlatformUser{
					UserID:           reconnectAuthorizingUserID,
					TokenKind:        metaMessengerTokenKindSystemUser,
					ClientBusinessID: reconnectBusinessID,
				},
				Inspection: metaMessengerTokenInspection{
					Type:                      metaMessengerTokenKindSystemUser,
					UserID:                    reconnectAuthorizingUserID,
					CheckedAt:                 checkedAt,
					Scopes:                    append([]string(nil), metaMessengerSystemUserRequiredScopes...),
					BusinessEdgeProofRequired: true,
				},
				BusinessAuthorityVerified: true,
				PageToken:                 "new-page-token", AuthorityToken: "new-authority-token",
				SubscriptionOperationID:        uuid.New(),
				SubscriptionOperationExpiresAt: time.Now().UTC().Add(metaMessengerSubscriptionOperationLease),
			})
			return rotateErr
		})
		return rotated, err
	}()
	require.NoError(t, err)

	changed, err := root.revokeMetaDeauthorizationTarget(
		metaDeauthorizationTarget{
			OrganizationID: fixture.account.OrganizationID,
			AccountID:      fixture.account.ID,
		},
		oldEventIssuedAt,
		"old-event-digest",
		time.Now().UTC(),
	)
	require.NoError(t, err)
	assert.False(t, changed)

	var account models.ChannelAccount
	require.NoError(t, root.DB.Preload("Credentials").First(&account, "id = ?", fixture.account.ID).Error)
	assert.NotEqual(t, metaregistry.OwnershipRevoked, stringConfigValue(account.Metadata, "meta_ownership_state"))
	var newOAuth models.ChannelCredential
	require.NoError(t, root.DB.First(&newOAuth, "id = ?", result.OAuthCredentialID).Error)
	assert.Equal(t, models.ChannelCredentialStatusActive, newOAuth.Status)
	assert.Equal(
		t,
		metaregistry.MessengerBusinessAuthoritySystemUserExactEdges,
		stringConfigValue(account.Metadata, metaregistry.MessengerBusinessAuthorityMetadataKey),
	)
	assert.True(t, metaregistry.MessengerBusinessAuthorityCurrent(
		account.Metadata,
		account.ExternalAccountID,
		newOAuth.ID,
		newOAuth.Version,
	))
	authorizedAt, err := time.Parse(
		time.RFC3339Nano,
		stringConfigValue(account.Metadata, metaMessengerAuthorizationGrantedAtKey),
	)
	require.NoError(t, err)
	ambiguousEvent := authorizedAt.UTC().Truncate(time.Second)
	if credentialSecond := newOAuth.CreatedAt.UTC().Truncate(time.Second); credentialSecond.After(ambiguousEvent) {
		ambiguousEvent = credentialSecond
	}
	changed, err = root.revokeMetaDeauthorizationTarget(
		metaDeauthorizationTarget{OrganizationID: fixture.account.OrganizationID, AccountID: fixture.account.ID},
		ambiguousEvent,
		"same-second-event-digest",
		ambiguousEvent.Add(time.Second),
	)
	require.Error(t, err)
	assert.ErrorContains(t, err, "ambiguous")
	assert.False(t, changed)
	require.NoError(t, root.DB.First(&account, "id = ?", fixture.account.ID).Error)
	assert.Equal(t, models.ChannelAccountStatusDegraded, account.Status)
	assert.False(t, boolConfigValue(account.Config, "outbound_enabled"))
	assert.False(t, boolConfigValue(account.Config, "ai_reply_enabled"))
	assert.Equal(t, "same-second-event-digest", stringConfigValue(account.Metadata, metaDeauthorizationPendingDigestKey))

	snapshot, err := root.loadMetaMessengerRevalidationSnapshot(
		fixture.account.OrganizationID,
		fixture.account.ID,
		ambiguousEvent.Add(2*time.Second),
	)
	require.NoError(t, err)
	reconciledAt := ambiguousEvent.Add(3 * time.Second)
	require.NoError(t, root.WithCommittedTenantApp(fixture.account.OrganizationID, func(scoped *App) error {
		// This synthetic reconciliation stands in for the in-process lifecycle
		// after its fresh Graph checker has repeated the exact BISU asset edges.
		applied, applyErr := scoped.applyMetaRegistryMutationWithMessengerAuthorityProof(metaregistry.MutationRequest{
			ChannelAccountID: snapshot.Account.ID,
			CredentialID:     snapshot.OAuth.ID, CredentialVersion: snapshot.OAuth.Version,
			WebhookCredentialID: snapshot.Webhook.ID, WebhookCredentialVersion: snapshot.Webhook.Version,
			Outcome: metaregistry.OwnershipVerified, Reason: "scheduled_graph_revalidation",
			CheckedAt: reconciledAt,
		}, metaregistry.OwnershipVerified, true)
		if applyErr != nil {
			return applyErr
		}
		if !applied {
			return errors.New("synthetic reconciliation was superseded")
		}
		return scoped.resolvePendingMetaDeauthorizationRevalidation(
			snapshot,
			metaregistry.OwnershipVerified,
			reconciledAt,
		)
	}))
	changed, err = root.revokeMetaDeauthorizationTarget(
		metaDeauthorizationTarget{OrganizationID: fixture.account.OrganizationID, AccountID: fixture.account.ID},
		ambiguousEvent,
		"same-second-event-digest",
		reconciledAt.Add(time.Second),
	)
	require.NoError(t, err, "the exact reconciled event must become idempotently completable")
	assert.False(t, changed)
	require.NoError(t, root.DB.First(&account, "id = ?", fixture.account.ID).Error)
	assert.Equal(t, models.ChannelAccountStatusPending, account.Status)
	assert.Equal(t, "awaiting_health", stringConfigValue(account.Metadata, "meta_activation_state"))
	assert.Nil(t, account.LastHealthCheckAt)
	assert.False(t, boolConfigValue(account.Config, "outbound_enabled"))
	assert.False(t, boolConfigValue(account.Config, "ai_reply_enabled"))

	genuineEvent := reconciledAt.Add(time.Second)
	changed, err = root.revokeMetaDeauthorizationTarget(
		metaDeauthorizationTarget{OrganizationID: fixture.account.OrganizationID, AccountID: fixture.account.ID},
		genuineEvent,
		"genuine-event-digest",
		genuineEvent.Add(time.Second),
	)
	require.NoError(t, err)
	assert.True(t, changed)
	targets, err := root.resolveAllMetaDeauthorizationTargets(
		"123",
		stringConfigValue(account.Metadata, "meta_authorizing_user_id"),
	)
	require.NoError(t, err)
	assert.Contains(t, targets, metaDeauthorizationTarget{
		OrganizationID: fixture.account.OrganizationID,
		AccountID:      fixture.account.ID,
	}, "a disconnected tombstone must remain resolvable after Redis completion failure")
	changed, err = root.revokeMetaDeauthorizationTarget(
		metaDeauthorizationTarget{OrganizationID: fixture.account.OrganizationID, AccountID: fixture.account.ID},
		genuineEvent,
		"genuine-event-digest",
		genuineEvent.Add(2*time.Second),
	)
	require.NoError(t, err, "a Redis completion failure must be able to retry the disconnected tombstone")
	assert.False(t, changed)
}

func TestMetaMessengerDeauthorizationSettlesPreexistingRevokedTombstone(t *testing.T) {
	root, fixture := newMetaMessengerSubscriptionFenceFixture(t, "780000000000111")
	revokedAt := time.Now().UTC()
	require.NoError(t, root.WithCommittedTenantApp(fixture.account.OrganizationID, func(scoped *App) error {
		applied, err := scoped.applyMetaRegistryMutation(metaregistry.MutationRequest{
			ChannelAccountID: fixture.account.ID,
			CredentialID:     fixture.oauth.ID, CredentialVersion: fixture.oauth.Version,
			WebhookCredentialID: fixture.webhook.ID, WebhookCredentialVersion: fixture.webhook.Version,
			Outcome: metaregistry.OwnershipRevoked, Reason: "scheduled_provider_revocation",
			CheckedAt: revokedAt,
		}, metaregistry.OwnershipRevoked)
		if err != nil {
			return err
		}
		if !applied {
			return errors.New("synthetic revocation was superseded")
		}
		return nil
	}))
	digest := "preexisting-tombstone-event"
	eventIssuedAt := revokedAt.Add(time.Second).Truncate(time.Second)
	changed, err := root.revokeMetaDeauthorizationTarget(
		metaDeauthorizationTarget{OrganizationID: fixture.account.OrganizationID, AccountID: fixture.account.ID},
		eventIssuedAt,
		digest,
		eventIssuedAt.Add(time.Second),
	)
	require.NoError(t, err)
	assert.False(t, changed)
	var account models.ChannelAccount
	require.NoError(t, root.DB.First(&account, "id = ?", fixture.account.ID).Error)
	assert.Equal(t, models.ChannelAccountStatusDisconnected, account.Status)
	assert.Equal(t, digest, stringConfigValue(account.Metadata, metaDeauthorizationEventDigestKey))
	assert.Equal(t, eventIssuedAt.Format(time.RFC3339), stringConfigValue(account.Metadata, metaDeauthorizationEventIssuedAtKey))
}

func TestMetaMessengerLifecycleUsesRealRedisForRateAndReplayFences(t *testing.T) {
	redisClient := testutil.SetupTestRedis(t)
	if redisClient == nil {
		t.Skip("TEST_REDIS_URL is required for the real Redis lifecycle test")
	}
	app := &App{Redis: redisClient, Log: testutil.NopLogger()}
	organizationID := uuid.New()
	userID := uuid.New()
	rateKey := "meta-messenger:rate:start:" + organizationID.String() + ":" + userID.String()
	digest := "deauth-" + uuid.NewString()
	replayKey := "meta-messenger:deauth:replay:" + digest
	nonce := "nonce-" + uuid.NewString()
	sessionID := "session-" + uuid.NewString()
	startKey := metaMessengerStartStateKey(organizationID, userID, nonce)
	selectionKey := metaMessengerSelectionStateKey(organizationID, userID, sessionID)
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		defer cancel()
		assert.NoError(t, redisClient.Del(ctx, rateKey, replayKey, startKey, selectionKey).Err())
	})

	first := testutil.NewJSONRequest(t, map[string]any{})
	allowed, err := app.requireMetaMessengerRateLimit(first, organizationID, userID, "start", 1, time.Minute)
	require.NoError(t, err)
	require.True(t, allowed)
	second := testutil.NewJSONRequest(t, map[string]any{})
	allowed, err = app.requireMetaMessengerRateLimit(second, organizationID, userID, "start", 1, time.Minute)
	require.NoError(t, err)
	require.False(t, allowed)
	require.Equal(t, fasthttp.StatusTooManyRequests, testutil.GetResponseStatusCode(second))

	claim, err := app.acquireMetaMessengerDeauthorization(t.Context(), digest)
	require.NoError(t, err)
	require.Equal(t, metaDeauthorizationClaimAcquired, claim.Status)
	concurrent, err := app.acquireMetaMessengerDeauthorization(t.Context(), digest)
	require.NoError(t, err)
	require.Equal(t, metaDeauthorizationClaimProcessing, concurrent.Status)
	// A target lookup or mutation failure releases only the matching processing
	// lease, allowing Meta's retry to resume incomplete revocation immediately.
	require.NoError(t, app.releaseMetaMessengerDeauthorization(t.Context(), claim))
	retry, err := app.acquireMetaMessengerDeauthorization(t.Context(), digest)
	require.NoError(t, err)
	require.Equal(t, metaDeauthorizationClaimAcquired, retry.Status)
	require.NoError(t, app.completeMetaMessengerDeauthorization(t.Context(), retry))
	replayed, err := app.acquireMetaMessengerDeauthorization(t.Context(), digest)
	require.NoError(t, err)
	require.Equal(t, metaDeauthorizationClaimCompleted, replayed.Status)
	ttl, err := redisClient.TTL(t.Context(), replayKey).Result()
	require.NoError(t, err)
	require.GreaterOrEqual(t, ttl, 23*time.Hour)

	require.NoError(t, redisClient.Set(t.Context(), startKey, "start-state", time.Minute).Err())
	_, err = redisClient.GetDel(
		t.Context(),
		metaMessengerStartStateKey(uuid.New(), userID, nonce),
	).Result()
	require.ErrorIs(t, err, redis.Nil, "another workspace must not consume the launch nonce")
	value, err := redisClient.GetDel(t.Context(), startKey).Result()
	require.NoError(t, err)
	require.Equal(t, "start-state", value)
	_, err = redisClient.GetDel(t.Context(), startKey).Result()
	require.ErrorIs(t, err, redis.Nil, "the launch nonce must be one-time")

	require.NoError(t, redisClient.Set(t.Context(), selectionKey, "selection-state", time.Minute).Err())
	_, err = redisClient.GetDel(
		t.Context(),
		metaMessengerSelectionStateKey(organizationID, uuid.New(), sessionID),
	).Result()
	require.ErrorIs(t, err, redis.Nil, "another user must not consume the selection session")
	value, err = redisClient.GetDel(t.Context(), selectionKey).Result()
	require.NoError(t, err)
	require.Equal(t, "selection-state", value)
	_, err = redisClient.GetDel(t.Context(), selectionKey).Result()
	require.ErrorIs(t, err, redis.Nil, "the selection session must be one-time")
}
