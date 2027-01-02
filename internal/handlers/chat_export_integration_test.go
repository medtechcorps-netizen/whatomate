package handlers

import (
	"archive/zip"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/redis/go-redis/v9"
	"github.com/shridarpatil/whatomate/internal/config"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/shridarpatil/whatomate/pkg/whatsapp"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/require"
	"github.com/valyala/fasthttp"
	"github.com/zerodha/fastglue"
	"gorm.io/gorm"
)

// These tests use the repository's disposable PostgreSQL fixture and skip
// unless TEST_DATABASE_URL is explicitly supplied. They start no containers.
// Vocabulary rows here are synthetic test setup, never a runtime rollout.
type chatExportFixture struct {
	app              *App
	org              *models.Organization
	user             *models.User
	role             *models.CustomRole
	account          *models.WhatsAppAccount
	contact          *models.Contact
	exportPermission models.Permission
}

func chatExportGrant(t *testing.T, db *gorm.DB, role *models.CustomRole, resource, action string) models.Permission {
	t.Helper()
	permission := models.Permission{Resource: resource, Action: action}
	require.NoError(t, db.Where("resource = ? AND action = ?", resource, action).FirstOrCreate(&permission).Error)
	require.NoError(t, db.Model(role).Association("Permissions").Append(&permission))
	return permission
}

func newChatExportFixture(t *testing.T, accountOptions ...testutil.WhatsAppAccountOption) chatExportFixture {
	t.Helper()
	db := testutil.SetupTestDB(t)
	org := testutil.CreateTestOrganization(t, db)
	role := &models.CustomRole{BaseModel: models.BaseModel{ID: uuid.New()}, OrganizationID: org.ID, Name: "Synthetic export agent"}
	require.NoError(t, db.Create(role).Error)
	permission := chatExportGrant(t, db, role, "chat", "export")
	chatExportGrant(t, db, role, "chat", "read")
	user := testutil.CreateTestUser(t, db, org.ID, testutil.WithRoleID(&role.ID))
	account := testutil.CreateTestWhatsAppAccountWith(t, db, org.ID, accountOptions...)
	contact := testutil.CreateTestContactWith(t, db, org.ID, testutil.WithContactAccount(account.Name))
	require.NoError(t, db.Model(contact).Update("assigned_user_id", user.ID).Error)
	return chatExportFixture{app: &App{ChatExportAudience: ChatExportAudience{byPermission: true}, DB: db, Config: &config.Config{}, Log: testutil.NopLogger()}, org: org, user: user, role: role, account: account, contact: contact, exportPermission: permission}
}

func (f chatExportFixture) message(t *testing.T, contact *models.Contact, account string, at time.Time) models.Message {
	t.Helper()
	message := models.Message{BaseModel: models.BaseModel{ID: uuid.New(), CreatedAt: at}, OrganizationID: contact.OrganizationID, ContactID: contact.ID, WhatsAppAccount: account, WhatsAppMessageID: uuid.NewString(), IngestedAt: &at, Direction: models.DirectionIncoming, MessageType: models.MessageTypeText, Content: "Synthetic Unicode 您好\nline two", Status: models.MessageStatusDelivered}
	require.NoError(t, f.app.DB.Create(&message).Error)
	return message
}

func (f chatExportFixture) snapshot(t *testing.T, req chatExportRequest) (*chatExportArchive, chatExportAccess) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 15*time.Second)
	defer cancel()
	var archive *chatExportArchive
	var access chatExportAccess
	err := f.app.chatExportReadTransaction(ctx, f.org.ID, true, func(scoped *App) error {
		var err error
		access, err = scoped.chatExportAccess(f.org.ID, f.user.ID)
		if err != nil {
			return err
		}
		archive, err = newChatExportArchive(time.Now().UTC(), req)
		if err != nil {
			return err
		}
		return scoped.buildChatExport(ctx, f.org.ID, f.user.ID, req, access, archive)
	})
	if archive != nil {
		t.Cleanup(archive.cleanup)
	}
	require.NoError(t, err)
	require.NoError(t, archive.finish())
	return archive, access
}

func TestChatExportPostgresSnapshotAllPagesTiesTenantAndAccount(t *testing.T) {
	f := newChatExportFixture(t, testutil.WithAccountName(strings.Repeat("医", 40)))
	at := time.Now().UTC().Add(-time.Hour).Truncate(time.Microsecond)
	var expected []uuid.UUID
	for index := 0; index < 45; index++ {
		contact := testutil.CreateTestContactWith(t, f.app.DB, f.org.ID, testutil.WithContactAccount(f.account.Name))
		require.NoError(t, f.app.DB.Model(contact).Updates(map[string]any{"assigned_user_id": f.user.ID, "metadata": models.JSONB{"manual_unread": true}}).Error)
		for message := 0; message < 5; message++ {
			expected = append(expected, f.message(t, contact, f.account.Name, at).ID)
		}
	}
	otherOrg := testutil.CreateTestOrganization(t, f.app.DB)
	foreign := testutil.CreateTestContact(t, f.app.DB, otherOrg.ID)
	f.message(t, foreign, f.account.Name, at)
	otherAccount := testutil.CreateTestWhatsAppAccount(t, f.app.DB, f.org.ID)
	f.message(t, f.contact, otherAccount.Name, at)
	req := chatExportRequest{Scope: "all", Account: "whatsapp:" + hex.EncodeToString([]byte(f.account.Name))}
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	var archive *chatExportArchive
	err := f.app.chatExportReadTransaction(ctx, f.org.ID, true, func(scoped *App) error {
		access, err := scoped.chatExportAccess(f.org.ID, f.user.ID)
		if err != nil {
			return err
		}
		first, err := scoped.chatExportPreview(f.org.ID, f.user.ID, req, access)
		if err != nil {
			return err
		}
		require.Equal(t, int64(225), first.Messages)
		require.Equal(t, int64(45), first.Conversations)
		require.Len(t, first.Rows, 40)
		require.NotEmpty(t, first.Next)
		page := req
		page.After = first.Next
		require.NoError(t, page.validate())
		selection := chatExportRequest{Scope: "selected", Account: req.Account, Selected: []string{first.Rows[0].Key}}
		require.NoError(t, selection.validate())
		selected, err := scoped.chatExportPreview(f.org.ID, f.user.ID, selection, access)
		require.NoError(t, err)
		require.Equal(t, int64(1), selected.Conversations)
		second, err := scoped.chatExportPreview(f.org.ID, f.user.ID, page, access)
		if err != nil {
			return err
		}
		require.Len(t, second.Rows, 5)
		require.Empty(t, second.Next)
		require.Equal(t, first.Messages, second.Messages)
		// Separate writer commits after the snapshot starts, with the exact same
		// provider/ingestion timestamp. It must not appear on a later keyset page.
		late := models.Message{BaseModel: models.BaseModel{ID: uuid.New(), CreatedAt: at}, OrganizationID: f.org.ID, ContactID: f.contact.ID, WhatsAppAccount: f.account.Name, IngestedAt: &at, Direction: models.DirectionIncoming, MessageType: models.MessageTypeText, Content: "arrived after snapshot", Status: models.MessageStatusDelivered}
		if err = f.app.DB.WithContext(ctx).Create(&late).Error; err != nil {
			return err
		}
		archive, err = newChatExportArchive(time.Now().UTC(), req)
		if err != nil {
			return err
		}
		return scoped.buildChatExport(ctx, f.org.ID, f.user.ID, req, access, archive)
	})
	if archive != nil {
		t.Cleanup(archive.cleanup)
	}
	require.NoError(t, err)
	require.ElementsMatch(t, expected, archive.IDs)
	require.Len(t, archive.IDs, 225)
	var read int64
	require.NoError(t, f.app.DB.Model(&models.Message{}).Where("id IN ? AND status = 'read'", expected).Count(&read).Error)
	require.Zero(t, read, "export must not acknowledge incoming messages")
	var untouched int64
	require.NoError(t, f.app.DB.Model(&models.Contact{}).Where("organization_id = ? AND metadata @> '{\"manual_unread\":true}'::jsonb", f.org.ID).Count(&untouched).Error)
	require.Equal(t, int64(45), untouched)
	forged := chatExportRequest{Scope: "selected", Selected: []string{"whatsapp:" + foreign.ID.String() + ":" + hex.EncodeToString([]byte(f.account.Name))}}
	_, err = f.app.chatExportPreview(f.org.ID, f.user.ID, forged, chatExportAccess{AllContacts: true})
	require.ErrorIs(t, err, errChatExportScopeChanged)
}

// The ordinary sender persists the missing-receipt error for both manual and
// automatic sends. Only automatic settlement adds a dispatch-state marker.
func TestChatExportPostgresUnconfirmedProviderReceipts(t *testing.T) {
	f := newChatExportFixture(t)
	at := time.Now().UTC()
	cases := []struct {
		errorText, providerID, phase string
		want                         string
	}{
		{errOutgoingProviderReceiptMissing.Error(), "", "", "unconfirmed: may have been sent"},
		{"synthetic transport failure", "", automaticAIDispatchStateUncertain, "unconfirmed: may have been sent"},
		{"synthetic admission failure", "", automaticAIDispatchStateRejected, "failed"},
		{errOutgoingProviderReceiptMissing.Error(), "synthetic-receipt", "", "failed"},
	}
	expected := make(map[uuid.UUID]string)
	for _, tc := range cases {
		metadata := models.JSONB{}
		if tc.phase != "" {
			metadata[automaticAIDispatchStateMetadataKey] = tc.phase
		}
		message := models.Message{
			BaseModel:      models.BaseModel{ID: uuid.New(), CreatedAt: at},
			OrganizationID: f.org.ID, ContactID: f.contact.ID, WhatsAppAccount: f.account.Name,
			WhatsAppMessageID: tc.providerID, IngestedAt: &at,
			Direction: models.DirectionOutgoing, MessageType: models.MessageTypeText,
			Content: "Synthetic outgoing message", Status: models.MessageStatusFailed,
			ErrorMessage: tc.errorText, Metadata: metadata,
		}
		require.NoError(t, f.app.DB.Create(&message).Error)
		expected[message.ID] = tc.want
	}
	archive, _ := f.snapshot(t, chatExportRequest{Scope: "all"})
	z, err := zip.OpenReader(archive.File.Name())
	require.NoError(t, err)
	defer z.Close()
	data, err := fs.ReadFile(&z.Reader, "messages.jsonl")
	require.NoError(t, err)
	transcript, err := fs.ReadFile(&z.Reader, "transcripts/00001-"+f.contact.ID.String()+".txt")
	require.NoError(t, err)
	for _, line := range strings.Split(strings.TrimSpace(string(data)), "\n") {
		var record chatExportMessage
		require.NoError(t, json.Unmarshal([]byte(line), &record))
		require.Contains(t, expected, record.ID)
		require.Equal(t, expected[record.ID], record.Delivery)
		require.Equal(t, "failed", record.StoredStatus)
		require.Contains(t, string(transcript), " OUTGOING · "+record.Delivery+"\nMessage: "+record.ID.String()+"\n")
		delete(expected, record.ID)
	}
	require.Empty(t, expected)
	for _, tc := range cases {
		require.NotContains(t, string(data), tc.errorText)
		require.NotContains(t, string(transcript), tc.errorText)
	}
}

func TestChatExportPostgresInteractiveActions(t *testing.T) {
	f := newChatExportFixture(t)
	type expected struct {
		text      string
		labels    []string
		reactions []string
	}
	cases := []struct {
		request OutgoingMessageRequest
		labels  []string
	}{
		{OutgoingMessageRequest{Type: models.MessageTypeInteractive, InteractiveType: "button", BodyText: "Button body",
			Buttons: []whatsapp.Button{{ID: "PRIVATE_OPTION", Title: "Yes"}, {ID: "PRIVATE_SECOND", Title: "No"}}}, []string{"Yes", "No"}},
		{OutgoingMessageRequest{Type: models.MessageTypeInteractive, InteractiveType: "list", BodyText: "List body",
			Buttons: []whatsapp.Button{{ID: "PRIVATE_LIST", Title: "First"}}}, []string{"First"}},
		{OutgoingMessageRequest{Type: models.MessageTypeInteractive, InteractiveType: "cta_url", BodyText: "Link body",
			ButtonText: "Read online", URL: "https://example.test/PRIVATE_LINK"}, []string{"Read online"}},
		{OutgoingMessageRequest{Type: models.MessageTypeInteractive, InteractiveType: "voice_call", BodyText: "Call body",
			DisplayText: "Call the team"}, []string{"Call the team"}},
		{OutgoingMessageRequest{Type: models.MessageTypeFlow, BodyText: "Flow body", FlowCTA: "Open form", FlowID: "PRIVATE_FLOW"}, []string{"Open form"}},
		{OutgoingMessageRequest{Type: models.MessageTypeTemplate, Template: &models.Template{Name: "example", BodyContent: "Template body",
			Buttons: models.JSONBArray{map[string]any{"type": "URL", "text": "Visit", "url": "https://example.test/PRIVATE_TEMPLATE"}}}}, []string{"Visit"}},
		{OutgoingMessageRequest{Type: models.MessageTypeText, Content: "Plain body"}, nil},
	}
	wants := make(map[uuid.UUID]expected)
	for _, tc := range cases {
		tc.request.Account, tc.request.Contact = f.account, f.contact
		message := f.app.createOutgoingMessage(tc.request, MessageSendOptions{})
		want := expected{text: message.Content, labels: tc.labels}
		switch tc.request.InteractiveType {
		case "list":
			// Older messages can have only the interactive body.
			message.Content = ""
		case "button":
			// Persisted provider variants can nest a reply or contain malformed fields.
			message.InteractiveData["buttons"] = append(message.InteractiveData["buttons"].([]any),
				map[string]any{"reply": map[string]any{"title": "Nested", "id": "PRIVATE_NESTED"}, "title": "obsolete"},
				map[string]any{"title": map[string]any{"url": "PRIVATE_MALFORMED"}},
				map[string]any{"title": "", "text": "Fallback"})
			want.labels = append(want.labels, "Nested", "Fallback")
		}
		if tc.request.Type == models.MessageTypeText {
			message.InteractiveData = models.JSONB{"button_text": "PRIVATE_UNRELATED", "buttons": []any{map[string]any{"title": "PRIVATE_UNRELATED"}}}
			message.Metadata = models.JSONB{
				"reactions": []any{
					map[string]any{"emoji": "👍", "from_phone": "PRIVATE_PHONE"},
					map[string]any{"emoji": "", "from_user": "PRIVATE_REMOVED"},
					map[string]any{"emoji": map[string]any{"value": "PRIVATE_MALFORMED"}},
					map[string]any{"emoji": "👩‍⚕️", "from_user": "PRIVATE_AGENT"},
					map[string]any{"emoji": "👍", "from_phone": "PRIVATE_SECOND"},
				},
				incomingReactionEventsMetadataKey: map[string]any{"PRIVATE_EVENT": "PRIVATE_HISTORY"},
			}
			want.reactions = []string{"👍", "👩‍⚕️", "👍"}
		} else if tc.request.Type == models.MessageTypeTemplate {
			message.Metadata = models.JSONB{"reactions": map[string]any{"emoji": "PRIVATE_WRONG_SHAPE"}}
		}
		require.NoError(t, f.app.DB.Create(message).Error)
		wants[message.ID] = want
	}

	req := chatExportRequest{Scope: "all"}
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	require.NoError(t, f.app.chatExportReadTransaction(ctx, f.org.ID, true, func(scoped *App) error {
		access, err := scoped.chatExportAccess(f.org.ID, f.user.ID)
		if err != nil {
			return err
		}
		preview, err := scoped.chatExportPreview(f.org.ID, f.user.ID, req, access)
		if err == nil {
			require.Equal(t, int64(len(cases)), preview.Messages)
			require.True(t, preview.CanDownload)
		}
		return err
	}))
	archive, _ := f.snapshot(t, req)
	z, err := zip.OpenReader(archive.File.Name())
	require.NoError(t, err)
	defer z.Close() //nolint:errcheck
	raw, err := fs.ReadFile(&z.Reader, "messages.jsonl")
	require.NoError(t, err)
	text, err := fs.ReadFile(&z.Reader, "transcripts/00001-"+f.contact.ID.String()+".txt")
	require.NoError(t, err)
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var record chatExportMessage
		require.NoError(t, json.Unmarshal([]byte(line), &record))
		require.Contains(t, wants, record.ID)
		want := wants[record.ID]
		require.Equal(t, want.text, record.Text)
		require.Equal(t, want.labels, record.ActionLabels)
		require.Equal(t, want.reactions, record.Reactions)
		if len(want.reactions) > 0 {
			require.Contains(t, string(text), "\nReaction: 👍\nReaction: 👩‍⚕️\nReaction: 👍\n")
		}
		for _, label := range want.labels {
			require.Contains(t, string(text), fmt.Sprintf("Action: %q\n", label))
		}
		delete(wants, record.ID)
	}
	require.Empty(t, wants)
	for _, data := range [][]byte{raw, text} {
		require.NotContains(t, string(data), "PRIVATE_")
		require.NotContains(t, string(data), "obsolete")
	}
}

func TestChatExportPostgresExactSessionAndActiveTransferCutoff(t *testing.T) {
	f := newChatExportFixture(t)
	cutoff := time.Now().UTC().Add(-time.Hour).Truncate(time.Microsecond)
	settings := models.ChatbotSettings{OrganizationID: f.org.ID, AgentAssignment: models.AgentAssignmentConfig{CurrentConversationOnly: true}}
	require.NoError(t, f.app.DB.Create(&settings).Error)
	session := models.ChatbotSession{OrganizationID: f.org.ID, ContactID: f.contact.ID, WhatsAppAccount: f.account.Name, PhoneNumber: f.contact.PhoneNumber, StartedAt: cutoff.Add(-time.Hour)}
	require.NoError(t, f.app.DB.Create(&session).Error)
	transfer := models.AgentTransfer{OrganizationID: f.org.ID, ContactID: f.contact.ID, WhatsAppAccount: f.account.Name, PhoneNumber: f.contact.PhoneNumber, AgentID: &f.user.ID, Status: models.TransferStatusActive, TransferredAt: cutoff}
	require.NoError(t, f.app.DB.Create(&transfer).Error)
	require.NoError(t, f.app.DB.Model(f.contact).Update("assigned_user_id", nil).Error)
	f.message(t, f.contact, f.account.Name, cutoff.Add(-time.Microsecond))
	at := f.message(t, f.contact, f.account.Name, cutoff)
	after := f.message(t, f.contact, f.account.Name, cutoff.Add(time.Microsecond))
	archive, access := f.snapshot(t, chatExportRequest{Scope: "all"})
	require.True(t, access.CurrentConversationOnly)
	require.ElementsMatch(t, []uuid.UUID{at.ID, after.ID}, archive.IDs)
	require.NoError(t, f.app.DB.Model(&transfer).Update("status", "resumed").Error)
	require.ErrorIs(t, f.app.revalidateChatExport(t.Context(), f.org.ID, f.user.ID, chatExportRequest{Scope: "all"}, access, archive.IDs), errChatExportScopeChanged)
}

func TestChatExportPostgresFreshRevocationBeforeResponse(t *testing.T) {
	for _, mutation := range []string{"permission", "assignment", "membership", "new_session"} {
		t.Run(mutation, func(t *testing.T) {
			f := newChatExportFixture(t)
			at := time.Now().UTC().Add(-time.Hour).Truncate(time.Microsecond)
			if mutation == "new_session" {
				require.NoError(t, f.app.DB.Create(&models.ChatbotSettings{OrganizationID: f.org.ID, AgentAssignment: models.AgentAssignmentConfig{CurrentConversationOnly: true}}).Error)
				require.NoError(t, f.app.DB.Create(&models.ChatbotSession{OrganizationID: f.org.ID, ContactID: f.contact.ID, WhatsAppAccount: f.account.Name, PhoneNumber: f.contact.PhoneNumber, StartedAt: at.Add(-time.Hour)}).Error)
			}
			f.message(t, f.contact, f.account.Name, at)
			archive, access := f.snapshot(t, chatExportRequest{Scope: "all"})
			require.Len(t, archive.IDs, 1)
			switch mutation {
			case "permission":
				require.NoError(t, f.app.DB.Model(f.role).Association("Permissions").Delete(&f.exportPermission))
			case "assignment":
				require.NoError(t, f.app.DB.Model(f.contact).Update("assigned_user_id", nil).Error)
			case "membership":
				require.NoError(t, f.app.DB.Where("organization_id = ? AND user_id = ?", f.org.ID, f.user.ID).Delete(&models.UserOrganization{}).Error)
			case "new_session":
				require.NoError(t, f.app.DB.Create(&models.ChatbotSession{OrganizationID: f.org.ID, ContactID: f.contact.ID, WhatsAppAccount: f.account.Name, PhoneNumber: f.contact.PhoneNumber, StartedAt: at.Add(time.Second)}).Error)
			}
			err := f.app.revalidateChatExport(t.Context(), f.org.ID, f.user.ID, chatExportRequest{Scope: "all"}, access, archive.IDs)
			require.Error(t, err)
			require.True(t, errors.Is(err, errChatExportDenied) || errors.Is(err, errChatExportScopeChanged))
		})
	}
}

func (f chatExportFixture) conversation(t *testing.T, contact *models.Contact, provider string) models.InboxConversation {
	t.Helper()
	account := models.ChannelAccount{OrganizationID: contact.OrganizationID, Channel: models.ChannelWhatsApp, Provider: provider, Name: "Synthetic inbox " + uuid.NewString(), ExternalAccountID: uuid.NewString(), Status: models.ChannelAccountStatusActive}
	if provider == "meta_legacy" {
		legacy := f.account
		if contact.OrganizationID != f.org.ID {
			legacy = testutil.CreateTestWhatsAppAccount(t, f.app.DB, contact.OrganizationID)
		}
		account.ExternalAccountID = "legacy-account:" + legacy.ID.String()
		account.Metadata = models.JSONB{"legacy_account_id": legacy.ID.String(), "legacy_account_name": legacy.Name}
	}
	require.NoError(t, f.app.DB.Where("organization_id = ? AND provider = ? AND external_account_id = ?", account.OrganizationID, provider, account.ExternalAccountID).FirstOrCreate(&account).Error)
	conversation := models.InboxConversation{OrganizationID: contact.OrganizationID, ChannelAccountID: account.ID, ContactID: contact.ID, Channel: models.ChannelWhatsApp, ExternalConversationID: uuid.NewString(), OpenedAt: time.Now().UTC()}
	require.NoError(t, f.app.DB.Create(&conversation).Error)
	return conversation
}

func TestChatExportPostgresBridgeDedupAndMismatchExclusion(t *testing.T) {
	f := newChatExportFixture(t)
	chatExportGrant(t, f.app.DB, f.role, "contacts", "read")
	chatExportGrant(t, f.app.DB, f.role, "conversations", "read")
	enableBookingCommerceTestEntitlement(t, f.app.DB, f.org.ID, f.user.ID, "omnichannel.enabled")
	at := time.Now().UTC().Add(-time.Hour)
	bridge := f.conversation(t, f.contact, "meta_legacy")
	legacy := f.message(t, f.contact, f.account.Name, at)
	require.NoError(t, f.app.DB.Model(&legacy).Update("inbox_conversation_id", bridge.ID).Error)
	native := f.conversation(t, f.contact, "synthetic_native")
	nativeMessage := f.message(t, f.contact, "", at)
	require.NoError(t, f.app.DB.Model(&nativeMessage).Updates(map[string]any{"inbox_conversation_id": native.ID, "is_reply": true}).Error)
	wrongContact := testutil.CreateTestContact(t, f.app.DB, f.org.ID)
	wrongConversation := f.conversation(t, wrongContact, "meta_legacy")
	mismatch := f.message(t, f.contact, f.account.Name, at)
	require.NoError(t, f.app.DB.Model(&mismatch).Update("inbox_conversation_id", wrongConversation.ID).Error)
	// Incoming cross-organization links are rejected by the ingestion trigger.
	// Keep the foreign bridge valid so tenant exclusion is tested against a
	// persisted row rather than bypassing that database invariant.
	foreign := newChatExportFixture(t)
	foreignConversation := foreign.conversation(t, foreign.contact, "meta_legacy")
	foreignLink := foreign.message(t, foreign.contact, foreign.account.Name, at)
	require.NoError(t, f.app.DB.Model(&foreignLink).Update("inbox_conversation_id", foreignConversation.ID).Error)
	// A rejected cross-org relink must also leave the valid local bridge intact.
	err := f.app.DB.Model(&legacy).Update("inbox_conversation_id", foreignConversation.ID).Error
	require.ErrorContains(t, err, "SQLSTATE 23503")
	var persistedLegacy models.Message
	require.NoError(t, f.app.DB.First(&persistedLegacy, "id = ?", legacy.ID).Error)
	require.NotNil(t, persistedLegacy.InboxConversationID)
	require.Equal(t, bridge.ID, *persistedLegacy.InboxConversationID)
	wrongAccount := testutil.CreateTestWhatsAppAccount(t, f.app.DB, f.org.ID)
	wrongAccountLink := f.message(t, f.contact, wrongAccount.Name, at)
	require.NoError(t, f.app.DB.Model(&wrongAccountLink).Update("inbox_conversation_id", bridge.ID).Error)
	archive, access := f.snapshot(t, chatExportRequest{Scope: "all"})
	require.True(t, access.NativeInbox)
	require.ElementsMatch(t, []uuid.UUID{legacy.ID, nativeMessage.ID}, archive.IDs)
	z, err := zip.OpenReader(archive.File.Name())
	require.NoError(t, err)
	defer z.Close()
	lines, err := fs.ReadFile(&z.Reader, "messages.jsonl")
	require.NoError(t, err)
	flagged := make([]uuid.UUID, 0, 1)
	for line := range strings.Lines(string(lines)) {
		var exported chatExportMessage
		require.NoError(t, json.Unmarshal([]byte(line), &exported))
		if exported.IsReply {
			require.Nil(t, exported.ReplyToID)
			flagged = append(flagged, exported.ID)
		}
	}
	require.Equal(t, []uuid.UUID{nativeMessage.ID}, flagged)
	// A retained role grant cannot reopen a suspended product, including when
	// that suspension happens after the archive snapshot has been built.
	require.NoError(t, f.app.DB.Model(&models.Subscription{}).Where("organization_id = ?", f.org.ID).Update("status", "paused").Error)
	require.ErrorIs(t, f.app.revalidateChatExport(t.Context(), f.org.ID, f.user.ID, chatExportRequest{Scope: "all"}, access, archive.IDs), errChatExportScopeChanged)
	legacyOnly, revoked := f.snapshot(t, chatExportRequest{Scope: "all"})
	require.False(t, revoked.NativeInbox)
	require.Equal(t, []uuid.UUID{legacy.ID}, legacyOnly.IDs)
}

func (f chatExportFixture) replyArchive(t *testing.T, req chatExportRequest) (map[uuid.UUID]chatExportMessage, string, string) {
	t.Helper()
	archive, _ := f.snapshot(t, req)
	z, err := zip.OpenReader(archive.File.Name())
	require.NoError(t, err)
	defer z.Close()
	data, err := fs.ReadFile(&z.Reader, "messages.jsonl")
	require.NoError(t, err)
	result := make(map[uuid.UUID]chatExportMessage)
	for line := range strings.Lines(string(data)) {
		var row chatExportMessage
		require.NoError(t, json.Unmarshal([]byte(line), &row))
		require.NotContains(t, result, row.ID)
		result[row.ID] = row
	}
	require.Len(t, result, len(archive.IDs))
	var transcript strings.Builder
	for _, name := range archive.Manifest.Files {
		if !strings.HasPrefix(name, "transcripts/") {
			continue
		}
		body, err := fs.ReadFile(&z.Reader, name)
		require.NoError(t, err)
		transcript.Write(body)
	}
	return result, transcript.String(), string(data)
}

func TestChatExportPostgresRedisLateAndStoredReplyVisibility(t *testing.T) {
	f := newChatExportFixture(t, func(a *models.WhatsAppAccount) { a.IsSMB = true })
	f.app = webhookTestApp(t)
	f.app.ChatExportAudience = ChatExportAudience{byPermission: true}
	base := time.Now().UTC().Truncate(time.Second).Add(-time.Hour)
	echo := func(id, body, target string, offset time.Duration) models.Message {
		t.Helper()
		event := map[string]any{
			"id": id, "type": "text", "timestamp": fmt.Sprint(base.Add(offset).Unix()),
			"from": "15550101001", "to": f.contact.PhoneNumber, "text": map[string]string{"body": body},
		}
		if target != "" {
			event["context"] = map[string]string{"id": target}
		}
		payload, err := json.Marshal(map[string]any{
			"object": "whatsapp_business_account",
			"entry": []any{map[string]any{"id": f.account.BusinessID, "changes": []any{map[string]any{
				"field": "smb_message_echoes",
				"value": map[string]any{
					"metadata":       map[string]string{"phone_number_id": f.account.PhoneID, "display_phone_number": "15550101001"},
					"message_echoes": []any{event},
				},
			}}}},
		})
		require.NoError(t, err)
		sendSignedWebhook(t, f.app, payload)
		f.app.WaitForBackgroundTasks()
		return requireSingleWAMIDMessage(t, f.app, *f.account, id)
	}

	originalID := "wamid.export." + uuid.NewString()
	late := echo("wamid.export."+uuid.NewString(), "Reply received first", originalID, 2*time.Minute)
	require.Nil(t, late.ReplyToMessageID)
	sealed, ok := late.Metadata[models.MessageCoexistencePendingQuoteMetadataKey].(string)
	require.True(t, ok && sealed != "")
	account := hex.EncodeToString([]byte(f.account.Name))
	selected := chatExportRequest{Scope: "selected", Selected: []string{"whatsapp:" + f.contact.ID.String() + ":" + account}}
	check := func(req chatExportRequest, parent *models.Message, children ...models.Message) {
		t.Helper()
		records, text, data := f.replyArchive(t, req)
		for _, content := range []string{text, data} {
			require.NotContains(t, content, models.MessageCoexistencePendingQuoteMetadataKey)
			require.False(t, strings.Contains(content, sealed))
		}
		for _, child := range children {
			r := records[child.ID]
			require.True(t, r.IsReply)
			if parent != nil {
				require.Equal(t, &parent.ID, r.ReplyToID)
			} else {
				require.Nil(t, r.ReplyToID)
			}
		}
		if parent == nil {
			require.Len(t, records, len(children))
			require.Equal(t, len(children), strings.Count(text, "\nReply target unavailable\n"))
			require.NotContains(t, text, "\nReply to: ")
			for _, secret := range []string{originalID, "Original from the previous session", uuid.NewSHA1(f.account.ID, []byte("coexistence-message:"+originalID)).String()} {
				require.False(t, strings.Contains(data, secret) || strings.Contains(text, secret))
			}
		} else {
			require.Len(t, records, len(children)+1)
			require.Contains(t, records, parent.ID)
			require.Equal(t, len(children), strings.Count(text, "\nReply to: "+parent.ID.String()+"\n"))
		}
	}
	check(selected, nil, late)
	original := echo(originalID, "Original from the previous session", "", 0)
	stored := echo("wamid.export."+uuid.NewString(), "Reply received last", originalID, 3*time.Minute)
	require.Equal(t, &original.ID, stored.ReplyToMessageID)
	check(selected, &original, late, stored)
	cutoff := base.Add(time.Minute)
	check(chatExportRequest{Scope: "filtered", Account: "whatsapp:" + account, From: &cutoff}, nil, late, stored)
	require.NoError(t, f.app.DB.Create(&models.ChatbotSettings{
		OrganizationID: f.org.ID, AgentAssignment: models.AgentAssignmentConfig{CurrentConversationOnly: true},
	}).Error)
	require.NoError(t, f.app.DB.Create(&models.AgentTransfer{
		OrganizationID: f.org.ID, ContactID: f.contact.ID, WhatsAppAccount: f.account.Name, PhoneNumber: f.contact.PhoneNumber,
		Status: models.TransferStatusActive, Source: models.TransferSourceManual, AgentID: &f.user.ID, TransferredAt: cutoff,
	}).Error)
	check(selected, nil, late, stored)
	persisted := requireSingleWAMIDMessage(t, f.app, *f.account, late.WhatsAppMessageID)
	require.Nil(t, persisted.ReplyToMessageID)
	require.False(t, persisted.IsReply)
	require.True(t, persisted.Metadata[models.MessageCoexistencePendingQuoteMetadataKey] == sealed)
}

func TestChatExportPostgresReplyParentBoundaries(t *testing.T) {
	f := newChatExportFixture(t)
	chatExportGrant(t, f.app.DB, f.role, "contacts", "read")
	db := f.app.DB
	at := time.Now().UTC().Truncate(time.Second).Add(-time.Hour)
	account := testutil.CreateTestWhatsAppAccount(t, db, f.org.ID)
	contact := testutil.CreateTestContactWith(t, db, f.org.ID, testutil.WithContactAccount(f.account.Name))
	wrongContact := f.message(t, contact, f.account.Name, at)
	wrongAccount := f.message(t, f.contact, account.Name, at)
	revoked := f.message(t, f.contact, f.account.Name, at)
	require.NoError(t, db.Model(&revoked).Update("metadata", models.JSONB{coexistenceMediaRevokedMetadataKey: true}).Error)
	removed := f.message(t, f.contact, f.account.Name, at)
	require.NoError(t, db.Delete(&removed).Error)
	bridge := f.conversation(t, f.contact, "meta_legacy")
	badThread := f.message(t, f.contact, f.account.Name, at)
	require.NoError(t, db.Model(&badThread).Update("inbox_conversation_id", bridge.ID).Error)
	parent := f.message(t, f.contact, f.account.Name, at)
	// The allowed parent and its child must fall on different keyset pages.
	padding := make([]models.Message, chatExportBatchSize)
	for i := range padding {
		when := at.Add(time.Second)
		padding[i] = models.Message{
			BaseModel: models.BaseModel{ID: uuid.New(), CreatedAt: when}, IngestedAt: &when,
			OrganizationID: f.org.ID, ContactID: f.contact.ID, WhatsAppAccount: f.account.Name, WhatsAppMessageID: uuid.NewString(),
			Direction: models.DirectionIncoming, MessageType: models.MessageTypeText, Content: "Synthetic between pages", Status: models.MessageStatusDelivered,
		}
	}
	require.NoError(t, db.Create(&padding).Error)
	child := func(parentID uuid.UUID) uuid.UUID {
		t.Helper()
		message := f.message(t, f.contact, f.account.Name, at.Add(time.Minute))
		if parentID == uuid.Nil {
			parentID = message.ID
		}
		require.NoError(t, db.Model(&message).Update("reply_to_message_id", parentID).Error)
		return message.ID
	}
	allowed := child(parent.ID)
	hidden := []uuid.UUID{child(wrongContact.ID), child(wrongAccount.ID), child(revoked.ID), child(removed.ID), child(badThread.ID), child(uuid.Nil)}
	records, text, data := f.replyArchive(t, chatExportRequest{Scope: "all"})
	require.Contains(t, records, wrongAccount.ID)
	require.Contains(t, records, wrongContact.ID)
	require.Equal(t, &parent.ID, records[allowed].ReplyToID)
	require.True(t, records[allowed].IsReply)
	require.Equal(t, 1, strings.Count(text, "\nReply to: "))
	require.Contains(t, text, "\nReply to: "+parent.ID.String()+"\n")
	for _, id := range hidden {
		require.True(t, records[id].IsReply)
		require.Nil(t, records[id].ReplyToID)
	}
	require.Equal(t, len(hidden), strings.Count(text, "\nReply target unavailable\n"))
	require.NotContains(t, data, removed.ID.String())
	require.NotContains(t, text, removed.ID.String())
}

func TestChatExportPostgresAdmissionReadOnlyAndMissingVocabulary(t *testing.T) {
	f := newChatExportFixture(t)
	f.app.Config.Database.RLSEnabled = true
	require.NoError(t, f.app.chatExportReadTransaction(t.Context(), f.org.ID, true, func(scoped *App) error {
		var tenant, readOnly, isolation string
		require.NoError(t, scoped.DB.Raw("SELECT current_setting('app.current_organization_id')").Scan(&tenant).Error)
		require.NoError(t, scoped.DB.Raw("SHOW transaction_read_only").Scan(&readOnly).Error)
		require.NoError(t, scoped.DB.Raw("SHOW transaction_isolation").Scan(&isolation).Error)
		require.Equal(t, f.org.ID.String(), tenant)
		require.Equal(t, "on", readOnly)
		require.Equal(t, "repeatable read", isolation)
		return nil
	}))
	// Delete only inside a rollback-only test transaction so another fixture
	// never observes vocabulary removal. Even superadmin cannot bypass absence.
	tx := f.app.DB.Begin()
	require.NoError(t, tx.Error)
	defer tx.Rollback()
	require.NoError(t, tx.Model(f.user).Update("is_super_admin", true).Error)
	require.NoError(t, tx.Delete(&f.exportPermission).Error)
	_, err := (&App{ChatExportAudience: ChatExportAudience{byPermission: true}, DB: tx, Log: testutil.NopLogger()}).chatExportAccess(f.org.ID, f.user.ID)
	require.ErrorIs(t, err, errChatExportUnavailable)
}

func TestChatExportPostgresPilotAudience(t *testing.T) {
	f := newChatExportFixture(t)
	sameRole := testutil.CreateTestUser(t, f.app.DB, f.org.ID, testutil.WithRoleID(&f.role.ID))
	admin := testutil.CreateTestUser(t, f.app.DB, f.org.ID, testutil.WithSuperAdmin())
	policy, err := ParseChatExportAudience("staff-v1," + f.org.ID.String() + "," + f.user.ID.String())
	require.NoError(t, err)
	check := func(scope ChatExportAudience, user uuid.UUID) error {
		t.Helper()
		app := &App{ChatExportAudience: scope, DB: f.app.DB, Log: testutil.NopLogger(), Config: f.app.Config}
		return app.chatExportReadTransaction(t.Context(), f.org.ID, false, func(scoped *App) error {
			_, e := scoped.chatExportAccess(f.org.ID, user)
			return e
		})
	}
	require.NoError(t, check(f.app.ChatExportAudience, sameRole.ID))
	require.NoError(t, check(f.app.ChatExportAudience, admin.ID))
	require.ErrorIs(t, check(ChatExportAudience{}, admin.ID), errChatExportUnavailable)
	require.NoError(t, check(policy, f.user.ID))
	require.ErrorIs(t, check(policy, sameRole.ID), errChatExportUnavailable)
	require.ErrorIs(t, check(policy, admin.ID), errChatExportUnavailable)
	promoted, err := ParseChatExportAudience("staff-v1," + f.org.ID.String() + "," + admin.ID.String())
	require.NoError(t, err)
	require.ErrorIs(t, check(promoted, admin.ID), errChatExportDenied)
	require.NoError(t, f.app.DB.Model(f.role).Association("Permissions").Delete(&f.exportPermission))
	require.ErrorIs(t, check(policy, f.user.ID), errChatExportDenied)
	require.NoError(t, check(f.app.ChatExportAudience, admin.ID))
}

func TestChatExportPostgresFallbackRejectsPreparedArchive(t *testing.T) {
	f := newChatExportFixture(t)
	f.message(t, f.contact, f.account.Name, time.Now().UTC().Add(-time.Hour).Truncate(time.Microsecond))
	req := chatExportRequest{Scope: "all"}
	archive, access := f.snapshot(t, req)
	require.Len(t, archive.IDs, 1)

	// Model revalidation on the closed reader after a successful preparation.
	// The permission and membership are both still active.
	reader := &App{DB: f.app.DB, Config: f.app.Config, Log: testutil.NopLogger()}
	err := reader.revalidateChatExport(t.Context(), f.org.ID, f.user.ID, req, access, archive.IDs)
	require.ErrorIs(t, err, errChatExportUnavailable)
	require.NoError(t, f.app.revalidateChatExport(t.Context(), f.org.ID, f.user.ID, req, access, archive.IDs))
}

func TestChatExportPostgresExactWorkspaceNeverFallsBack(t *testing.T) {
	f := newChatExportFixture(t)
	foreign := testutil.CreateTestOrganization(t, f.app.DB)
	for _, header := range []string{"", "not-a-uuid", foreign.ID.String()} {
		r := testutil.NewJSONRequest(t, chatExportRequest{Scope: "all"})
		testutil.SetAuthContext(r, f.org.ID, f.user.ID)
		if header != "" {
			r.RequestCtx.Request.Header.Set("X-Organization-ID", header)
		}
		require.NoError(t, f.app.PreviewChatExport(r))
		require.Equal(t, fasthttp.StatusForbidden, r.RequestCtx.Response.StatusCode())
		require.False(t, r.RequestCtx.Response.IsBodyStream())
	}
	require.NoError(t, f.app.DB.Model(f.role).Association("Permissions").Delete(&f.exportPermission))
	r := testutil.NewGETRequest(t)
	testutil.SetAuthContext(r, f.org.ID, f.user.ID)
	r.RequestCtx.Request.Header.Set("X-Organization-ID", f.org.ID.String())
	require.NoError(t, f.app.GetChatExportCapabilities(r))
	var capability struct {
		Available bool `json:"available"`
	}
	testutil.ParseEnvelopeResponse(t, r, &capability)
	require.False(t, capability.Available)
}

func chatExportTestRedis(t *testing.T) *redis.Client {
	t.Helper()
	url := os.Getenv("TEST_REDIS_URL")
	if url == "" {
		t.Skip("TEST_REDIS_URL required for export coordination integration")
	}
	options, err := redis.ParseURL(url)
	require.NoError(t, err)
	client := redis.NewClient(options)
	t.Cleanup(func() { _ = client.Close() })
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	require.NoError(t, client.Ping(ctx).Err())
	return client
}

func TestChatExportPostgresRedisRetainsArchiveAndOwnerUntilClose(t *testing.T) {
	client := chatExportTestRedis(t)
	fixtures := []chatExportFixture{newChatExportFixture(t), newChatExportFixture(t), newChatExportFixture(t)}
	var responses []*fastglue.Request
	t.Cleanup(func() {
		for _, response := range responses {
			_ = response.RequestCtx.Response.CloseBodyStream()
		}
	})
	request := func(f chatExportFixture) *fastglue.Request {
		f.app.Redis = client
		r := testutil.NewJSONRequest(t, chatExportRequest{Scope: "all", RequestID: uuid.New()})
		testutil.SetAuthContext(r, f.org.ID, f.user.ID)
		r.RequestCtx.Request.Header.Set("X-Organization-ID", f.org.ID.String())
		require.NoError(t, f.app.DownloadChatExport(r))
		responses = append(responses, r)
		return r
	}
	for _, f := range fixtures {
		f.message(t, f.contact, f.account.Name, time.Now().UTC().Add(-time.Hour))
	}
	first := request(fixtures[0])
	require.Equal(t, fasthttp.StatusOK, first.RequestCtx.Response.StatusCode())
	require.True(t, first.RequestCtx.Response.IsBodyStream())
	require.Equal(t, 1, len(chatExportArchives))
	require.Zero(t, len(chatExportSlots), "no DB builder slot remains while streaming")
	owner := chatExportOwnerKey(fixtures[0].org.ID, fixtures[0].user.ID)
	exists, err := client.Exists(t.Context(), owner).Result()
	require.NoError(t, err)
	require.Equal(t, int64(1), exists)
	duplicate := request(fixtures[0])
	require.Equal(t, fasthttp.StatusTooManyRequests, duplicate.RequestCtx.Response.StatusCode())
	second := request(fixtures[1])
	require.Equal(t, fasthttp.StatusOK, second.RequestCtx.Response.StatusCode())
	require.Equal(t, 2, len(chatExportArchives))
	third := request(fixtures[2])
	require.Equal(t, fasthttp.StatusTooManyRequests, third.RequestCtx.Response.StatusCode())
	stream, ok := first.RequestCtx.Response.BodyStream().(*chatExportDownload)
	require.True(t, ok)
	archivePath := stream.archive.File.Name()
	require.NoError(t, first.RequestCtx.Response.CloseBodyStream())
	require.Equal(t, 1, len(chatExportArchives))
	_, err = os.Stat(archivePath)
	require.ErrorIs(t, err, os.ErrNotExist)
	exists, err = client.Exists(t.Context(), owner).Result()
	require.NoError(t, err)
	require.Zero(t, exists)
	fourth := request(fixtures[2])
	require.Equal(t, fasthttp.StatusOK, fourth.RequestCtx.Response.StatusCode())
}
