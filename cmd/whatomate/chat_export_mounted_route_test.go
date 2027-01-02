package main

import (
	"archive/zip"
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"io"
	"io/fs"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/shridarpatil/whatomate/internal/config"
	"github.com/shridarpatil/whatomate/internal/handlers"
	"github.com/shridarpatil/whatomate/internal/middleware"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/require"
	"github.com/valyala/fasthttp"
	"github.com/zerodha/fastglue"
)

// This serial test installs RLS only on the disposable PostgreSQL fixture.
func TestChatExportMountedSelectedWorkspaceAndRevocationUnderRLS(t *testing.T) {
	testMountedReaderExport(t, false)
}

func TestChatExportMountedFallbackClosedUnderRLS(t *testing.T) {
	testMountedReaderExport(t, true)
}

func testMountedReaderExport(t *testing.T, closed bool) {
	t.Helper()
	admin, runtimeRole := testutil.OpenIsolatedTestDatabaseAsAdmin(t)
	redis := testutil.SetupTestRedis(t)
	if redis == nil {
		t.Skip("TEST_REDIS_URL required for mounted Chat Export")
	}
	reseller := testutil.CreateTestReseller(t, admin)
	home := testutil.CreateTestOrganizationForReseller(t, admin, reseller.ID)
	selected := testutil.CreateTestOrganizationForReseller(t, admin, reseller.ID)
	homeRole := testutil.CreateTestRoleWithKeys(t, admin, home.ID, "home-chat-exporter", []string{"chat:read"})
	selectedRole := testutil.CreateTestRoleWithKeys(t, admin, selected.ID, "selected-chat-exporter", []string{"chat:read"})

	// Model an installed permission independently of how the database was provisioned.
	exportPermission := models.Permission{Resource: models.ResourceChat, Action: models.ActionExport}
	installed := admin.Where("resource = ? AND action = ?", exportPermission.Resource, exportPermission.Action).
		FirstOrCreate(&exportPermission)
	require.NoError(t, installed.Error)
	roles := []*models.CustomRole{homeRole, selectedRole}
	t.Cleanup(func() {
		for _, role := range roles {
			if err := admin.Model(role).Association("Permissions").Delete(&exportPermission); err != nil {
				t.Errorf("remove synthetic Chat Export permission grant: %v", err)
			}
		}
		if installed.RowsAffected == 1 {
			if err := admin.Unscoped().Delete(&exportPermission).Error; err != nil {
				t.Errorf("remove synthetic Chat Export permission: %v", err)
			}
		}
	})
	require.NoError(t, admin.Model(homeRole).Association("Permissions").Append(&exportPermission))
	password := uuid.NewString()
	operatorRole := testutil.CreateTestRoleWithKeys(t, admin, selected.ID, "editor", []string{"roles:write"})
	operator := testutil.CreateTestUser(t, admin, selected.ID, testutil.WithRoleID(&operatorRole.ID), testutil.WithPassword(password))
	user := testutil.CreateTestUser(t, admin, home.ID, testutil.WithRoleID(&homeRole.ID), testutil.WithPassword(password))
	require.False(t, user.IsSuperAdmin)
	membership := models.UserOrganization{
		UserID: user.ID, OrganizationID: selected.ID, RoleID: &selectedRole.ID, Source: models.MembershipSourceDirect,
	}
	require.NoError(t, admin.Create(&membership).Error)

	homeAccount := testutil.CreateTestWhatsAppAccount(t, admin, home.ID)
	selectedAccount := testutil.CreateTestWhatsAppAccount(t, admin, selected.ID)
	at := time.Now().UTC().Add(-time.Minute).Truncate(time.Microsecond)
	addMessage := func(workspace uuid.UUID, accountName string, assigned bool, content string) models.Message {
		t.Helper()
		contact := testutil.CreateTestContactWith(t, admin, workspace, testutil.WithContactAccount(accountName))
		if assigned {
			require.NoError(t, admin.Model(contact).Update("assigned_user_id", user.ID).Error)
		}
		message := models.Message{
			BaseModel:      models.BaseModel{ID: uuid.New(), CreatedAt: at},
			OrganizationID: workspace, ContactID: contact.ID, WhatsAppAccount: accountName,
			WhatsAppMessageID: uuid.NewString(), IngestedAt: &at, Direction: models.DirectionIncoming,
			MessageType: models.MessageTypeText, Content: content, Status: models.MessageStatusDelivered,
		}
		require.NoError(t, admin.Create(&message).Error)
		return message
	}
	wanted := addMessage(selected.ID, selectedAccount.Name, true, "Synthetic selected workspace transcript")
	hidden := addMessage(selected.ID, selectedAccount.Name, false, "Synthetic unassigned transcript")
	fallback := addMessage(home.ID, homeAccount.Name, true, "Synthetic home workspace transcript")

	runtime := openIsolatedMountedTenantRuntime(t, admin, runtimeRole)
	ctx, cancel := context.WithTimeout(t.Context(), 45*time.Second)
	defer cancel()

	cfg := &config.Config{
		Database: config.DatabaseConfig{RLSEnabled: true, RuntimeRole: runtimeRole},
		JWT:      config.JWTConfig{Secret: testutil.TestJWTSecret, AccessExpiryMins: 15, RefreshExpiryDays: 7},
	}
	app := &handlers.App{DB: runtime.WithContext(ctx), Redis: redis, Config: cfg, Log: testutil.NopLogger()}
	// The fallback server leaves the root audience at its zero value.
	// Opt in only the original fixture so it still exercises positive grants.
	if !closed {
		policy, err := handlers.ParseChatExportAudience("permissions")
		require.NoError(t, err)
		app.ChatExportAudience = policy
	}
	glue := fastglue.NewGlue()
	glue.Before(middleware.SecurityHeaders())
	glue.Before(middleware.Recovery(app.Log))
	glue.Before(middleware.CSRFProtection())
	setupRoutes(glue, app, app.Log, "", redis, cfg)
	login := laneAInvoke(glue, fasthttp.MethodPost, "/api/auth/login", nil, nil, map[string]string{"email": user.Email, "password": password})
	require.Equal(t, fasthttp.StatusOK, login.Response.StatusCode())
	var identity struct {
		Data struct {
			User struct {
				OrganizationID uuid.UUID `json:"organization_id"`
			} `json:"user"`
		} `json:"data"`
	}
	require.NoError(t, json.Unmarshal(login.Response.Body(), &identity))
	require.Equal(t, home.ID, identity.Data.User.OrganizationID)
	jar := laneACookieJar{}
	jar.absorb(t, login)
	require.NotEmpty(t, jar["whm_access"])
	require.NotEmpty(t, jar["whm_csrf"])

	post := func(workspace uuid.UUID, path, csrf, account string) *fasthttp.RequestCtx {
		headers := map[string]string{"X-Organization-ID": workspace.String()}
		if csrf != "" {
			headers["X-CSRF-Token"] = csrf
		}
		body := map[string]string{"scope": "all", "request_id": uuid.NewString()}
		if account != "" {
			body["account"] = "whatsapp:" + hex.EncodeToString([]byte(account))
		}
		return laneAInvoke(glue, fasthttp.MethodPost, path, jar, headers, body)
	}
	const previewPath = "/api/chat-exports/preview"
	const downloadPath = "/api/chat-exports/download"
	csrf := jar["whm_csrf"]
	operatorLogin := laneAInvoke(glue, fasthttp.MethodPost, "/api/auth/login", nil, nil, map[string]string{"email": operator.Email, "password": password})
	require.Equal(t, fasthttp.StatusOK, operatorLogin.Response.StatusCode())
	editorJar := laneACookieJar{}
	editorJar.absorb(t, operatorLogin)
	setRole := func(keys ...string) {
		t.Helper()
		response := laneAInvoke(glue, fasthttp.MethodPut, "/api/roles/"+selectedRole.ID.String(), editorJar,
			map[string]string{"X-Organization-ID": selected.ID.String(), "X-CSRF-Token": editorJar["whm_csrf"]},
			map[string]any{"permissions": keys})
		require.Equal(t, fasthttp.StatusOK, response.Response.StatusCode(), string(response.Response.Body()))
	}
	capability := func(workspace uuid.UUID) bool {
		t.Helper()
		response := laneAInvoke(glue, fasthttp.MethodGet, "/api/chat-exports/capabilities", jar,
			map[string]string{"X-Organization-ID": workspace.String()}, nil)
		require.Equal(t, fasthttp.StatusOK, response.Response.StatusCode())
		var body struct {
			Data struct {
				Available *bool `json:"available"`
			} `json:"data"`
		}
		require.NoError(t, json.Unmarshal(response.Response.Body(), &body))
		require.NotNil(t, body.Data.Available)
		return *body.Data.Available
	}
	if closed {
		setRole("chat:read", "chat:export")
		for _, workspace := range []uuid.UUID{home.ID, selected.ID} {
			require.False(t, capability(workspace))
			for _, path := range []string{previewPath, downloadPath} {
				out := post(workspace, path, csrf, "")
				require.Equal(t, fasthttp.StatusForbidden, out.Response.StatusCode())
				require.Contains(t, string(out.Response.Body()), "chat_export_unavailable")
				require.False(t, out.Response.IsBodyStream())
				require.Empty(t, out.Response.Header.Peek("Content-Disposition"))
				require.NotContains(t, string(out.Response.Body()), wanted.Content)
				require.NotContains(t, string(out.Response.Body()), hidden.Content)
				require.NotContains(t, string(out.Response.Body()), fallback.Content)
			}
		}
		headers := map[string]string{"X-Organization-ID": selected.ID.String(), "X-CSRF-Token": csrf}
		stop := laneAInvoke(glue, fasthttp.MethodPost, "/api/chat-exports/"+uuid.NewString()+"/cancel", jar, headers, map[string]any{})
		require.Equal(t, fasthttp.StatusOK, stop.Response.StatusCode())
		// No Learning writer or provider-backed address handler on the reader.
		for _, path := range []string{"/api/copilot/learning/propose", "/api/copilot/learning/approve", "/api/copilot/learning-address"} {
			out := laneAInvoke(glue, fasthttp.MethodPost, path, jar, headers, map[string]any{})
			require.Contains(t, []int{fasthttp.StatusNotFound, fasthttp.StatusMethodNotAllowed}, out.Response.StatusCode(), path)
		}
		return
	}
	require.False(t, capability(selected.ID))
	require.True(t, capability(home.ID))
	setRole("chat:read", "chat:export")
	require.True(t, capability(selected.ID))
	missingCSRF := post(selected.ID, downloadPath, "", selectedAccount.Name)
	require.Equal(t, fasthttp.StatusForbidden, missingCSRF.Response.StatusCode())
	require.Contains(t, string(missingCSRF.Response.Body()), "CSRF token mismatch")
	require.False(t, missingCSRF.Response.IsBodyStream())

	assertPreview := func(workspace uuid.UUID, account string) {
		t.Helper()
		response := post(workspace, previewPath, csrf, account)
		require.Equal(t, fasthttp.StatusOK, response.Response.StatusCode())
		var body struct {
			Data struct {
				Messages      int  `json:"messages"`
				Conversations int  `json:"conversations"`
				CanDownload   bool `json:"can_download"`
			} `json:"data"`
		}
		require.NoError(t, json.Unmarshal(response.Response.Body(), &body))
		require.Equal(t, 1, body.Data.Messages)
		require.Equal(t, 1, body.Data.Conversations)
		require.True(t, body.Data.CanDownload)
	}
	assertPreview(selected.ID, selectedAccount.Name)

	download := post(selected.ID, downloadPath, csrf, selectedAccount.Name)
	require.Equal(t, fasthttp.StatusOK, download.Response.StatusCode())
	require.Equal(t, "application/zip", string(download.Response.Header.ContentType()))
	require.Contains(t, string(download.Response.Header.Peek("Content-Disposition")), "attachment")
	require.True(t, download.Response.IsBodyStream())
	t.Cleanup(func() { _ = download.Response.CloseBodyStream() })
	const maxFixtureZIP = 1 << 20
	raw, err := io.ReadAll(io.LimitReader(download.Response.BodyStream(), maxFixtureZIP+1))
	require.NoError(t, err)
	require.LessOrEqual(t, len(raw), maxFixtureZIP)
	require.NoError(t, download.Response.CloseBodyStream())
	zipped, err := zip.NewReader(bytes.NewReader(raw), int64(len(raw)))
	require.NoError(t, err)
	transcript, err := fs.ReadFile(zipped, "transcripts/00001-"+wanted.ContactID.String()+".txt")
	require.NoError(t, err)
	require.Contains(t, string(transcript), wanted.Content)
	rows, err := fs.ReadFile(zipped, "messages.jsonl")
	require.NoError(t, err)
	// Unmarshal the complete file so a second JSONL record is refused.
	var message struct {
		ID        uuid.UUID `json:"id"`
		ContactID uuid.UUID `json:"contact_id"`
		Text      string    `json:"text"`
	}
	require.NoError(t, json.Unmarshal(rows, &message))
	require.Equal(t, wanted.ID, message.ID)
	require.Equal(t, wanted.ContactID, message.ContactID)
	require.Equal(t, wanted.Content, message.Text)

	setRole("chat:read")
	require.False(t, capability(selected.ID))
	require.True(t, capability(home.ID))
	revoked := post(selected.ID, downloadPath, csrf, selectedAccount.Name)
	require.Equal(t, fasthttp.StatusForbidden, revoked.Response.StatusCode())
	require.False(t, revoked.Response.IsBodyStream())
	setRole("chat:read", "chat:export")
	removed := admin.Delete(&membership)
	require.NoError(t, removed.Error)
	require.EqualValues(t, 1, removed.RowsAffected)
	// Without an account filter, a fallback to the home workspace would
	// otherwise make its assigned chat downloadable.
	denied := post(selected.ID, downloadPath, csrf, "")
	require.Equal(t, fasthttp.StatusForbidden, denied.Response.StatusCode())
	require.Empty(t, denied.Response.Header.Peek("Content-Disposition"))
	require.False(t, denied.Response.IsBodyStream())
	require.Contains(t, string(denied.Response.Body()), "chat_export_denied")
	require.NotContains(t, string(denied.Response.Body()), fallback.Content)
	assertPreview(home.ID, "")

	for _, original := range []models.Message{wanted, hidden, fallback} {
		var stored models.Message
		require.NoError(t, admin.First(&stored, "id = ?", original.ID).Error)
		require.Equal(t, original.Status, stored.Status)
		require.Equal(t, original.Content, stored.Content)
	}
}
