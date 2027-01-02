package handlers

import (
	"archive/zip"
	"context"
	"encoding/json"
	"io"
	"io/fs"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/redis/go-redis/v9"
	channelapi "github.com/shridarpatil/whatomate/internal/channel"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"github.com/valyala/fasthttp"
	"github.com/zerodha/fastglue"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
)

func TestChatExportPureAudience(t *testing.T) {
	org, staff, other := uuid.New(), uuid.New(), uuid.New()
	pair := "staff-v1," + org.String() + "," + staff.String()
	restricted, err := ParseChatExportAudience(pair)
	require.NoError(t, err)
	require.True(t, restricted.includes(org, staff))
	require.False(t, restricted.includes(org, other))
	require.False(t, restricted.includes(other, staff))
	require.False(t, restricted.includes(staff, org))
	for _, raw := range []string{"", "off", " ", "all", "permissions ", "staff-v1", pair + ",", pair + ",extra", pair + " ",
		"staff-v1," + org.String() + "," + org.String(), "staff-v1," + org.String() + "," + uuid.Nil.String(),
		"staff-v1," + uuid.Nil.String() + "," + staff.String(), "staff-v1,ABCDEF12-3456-4789-ABCD-123456789012," + staff.String(),
		"staff-v1," + org.String() + ",", "staff-v2," + org.String() + "," + staff.String()} {
		deny, parseErr := ParseChatExportAudience(raw)
		if raw == "" || raw == "off" {
			require.NoError(t, parseErr)
		} else {
			require.Error(t, parseErr)
			require.EqualError(t, parseErr, "invalid Chat Export audience")
		}
		require.Equal(t, ChatExportAudience{}, deny)
		require.False(t, deny.includes(org, staff))
		require.False(t, deny.includes(uuid.Nil, uuid.Nil))
	}
	standard, err := ParseChatExportAudience("permissions")
	require.NoError(t, err)
	require.True(t, standard.includes(org, other))
	require.False(t, standard.includes(org, uuid.Nil))
	// Do not touch a permission table for an unapproved scope. A scoped
	// application cannot replace the root audience with its own setting.
	root := &App{ChatExportAudience: restricted}
	scoped := &App{root: root, ChatExportAudience: standard}
	_, err = scoped.chatExportAccess(org, other)
	require.ErrorIs(t, err, errChatExportUnavailable)
	_, err = scoped.chatExportAccess(other, staff)
	require.ErrorIs(t, err, errChatExportUnavailable)
	_, err = (&App{}).chatExportAccess(org, staff)
	require.ErrorIs(t, err, errChatExportUnavailable)
}

func TestChatExportPureUnavailableStoreKeepsExportRetryable(t *testing.T) {
	app := &App{}
	for name, handler := range map[string]func(*fastglue.Request) error{
		"capabilities": app.GetChatExportCapabilities,
		"preview":      app.PreviewChatExport,
		"download":     app.DownloadChatExport,
		"cancel":       app.CancelChatExport,
	} {
		t.Run(name, func(t *testing.T) {
			r := testutil.NewJSONRequest(t, map[string]any{})
			org, user := uuid.New(), uuid.New()
			testutil.SetAuthContext(r, org, user)
			testutil.SetHeader(r, "X-Organization-ID", org.String())
			require.NoError(t, handler(r))
			require.Equal(t, fasthttp.StatusServiceUnavailable, testutil.GetResponseStatusCode(r))
			var body struct {
				ErrorType string `json:"error_type"`
			}
			require.NoError(t, json.Unmarshal(testutil.GetResponseBody(r), &body))
			require.Equal(t, "chat_export_failed", body.ErrorType)
		})
	}
}

// The physical database fixture exercises fallback to an existing home workspace.
// Check the exact denial signal and preserve operational failures at both
// authority reads without requiring PostgreSQL for the error cases.
func TestChatExportPureWorkspaceErrorClassification(t *testing.T) {
	require.True(t, organizationAccessDenied(errExplicitOrganizationUnavailable))
}

func TestChatExportPureWorkspaceAuthorityFaults(t *testing.T) {
	org, user := uuid.New(), uuid.New()
	for _, tc := range []struct {
		name       string
		header     uuid.UUID
		faultTable string
		fault      error
		status     int
		code       string
	}{
		{"workspace_override_user_query", uuid.New(), "users", gorm.ErrInvalidDB, 503, "chat_export_failed"},
		{"workspace_override_membership_query", uuid.New(), "user_organizations", context.DeadlineExceeded, 408, "chat_export_timeout"},
		{"workspace_lookup_absent", org, "purpose", gorm.ErrRecordNotFound, 403, "chat_export_denied"},
		{"workspace_lookup_unavailable", org, "purpose", gorm.ErrInvalidDB, 503, "chat_export_failed"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			db := dryRunPostgres(t)
			hits := 0
			inject := func(tx *gorm.DB) { hits++; tx.AddError(tc.fault) }
			require.NoError(t, db.Callback().Query().Before("gorm:query").Register("test:workspace_authority_read", func(tx *gorm.DB) {
				if tx.Statement.Table == tc.faultTable {
					inject(tx)
				}
			}))
			require.NoError(t, db.Callback().Row().Before("gorm:row").Register("test:workspace_purpose_read", func(tx *gorm.DB) {
				if tc.faultTable == "purpose" {
					inject(tx)
				}
			}))
			app := &App{DB: db}
			req := testutil.NewJSONRequest(t, chatExportRequest{Scope: "all"})
			testutil.SetAuthContext(req, org, user)
			testutil.SetHeader(req, "X-Organization-ID", tc.header.String())
			_, _, err := app.chatExportActor(req)
			if tc.status == fasthttp.StatusForbidden {
				require.ErrorIs(t, err, errChatExportDenied)
			} else {
				require.ErrorIs(t, err, tc.fault)
			}
			require.NoError(t, app.PreviewChatExport(req))
			require.Equal(t, tc.status, testutil.GetResponseStatusCode(req))
			var response struct {
				Code string `json:"error_type"`
			}
			require.NoError(t, json.Unmarshal(testutil.GetResponseBody(req), &response))
			require.Equal(t, tc.code, response.Code)
			require.Equal(t, 2, hits)
			require.False(t, req.RequestCtx.Response.IsBodyStream())
		})
	}
}

func TestChatExportPureFreshWorkspacePermissionFaults(t *testing.T) {
	org, user := uuid.New(), uuid.New()
	for _, table := range []string{"membership", "role"} {
		t.Run(table, func(t *testing.T) {
			db := dryRunPostgres(t)
			hits := 0
			require.NoError(t, db.Callback().Query().Before("gorm:query").Register("test:fresh_export_permission", func(tx *gorm.DB) {
				switch dest := tx.Statement.Dest.(type) {
				case *int64:
					require.Equal(t, "permissions", tx.Statement.Table)
					*dest = 1
					tx.RowsAffected = 1
				case *[]models.UserOrganization:
					if table == "membership" {
						hits++
						tx.AddError(gorm.ErrInvalidDB)
					} else {
						*dest = []models.UserOrganization{{UserID: user, OrganizationID: org}}
					}
				case *models.UserOrganization:
					hits++
					tx.AddError(gorm.ErrInvalidDB)
				}
			}))
			_, err := (&App{ChatExportAudience: ChatExportAudience{byPermission: true}, DB: db}).chatExportAccess(org, user)
			require.Equal(t, 1, hits)
			require.ErrorIs(t, err, gorm.ErrInvalidDB)
		})
	}
}

func TestChatExportPureResponseCloseReleasesArchiveOnce(t *testing.T) {
	archive, err := newChatExportArchive(time.Now(), chatExportRequest{Scope: "all"})
	require.NoError(t, err)
	path, spool := archive.File.Name(), archive.JSONL.Name()
	var releases atomic.Int32
	response := &chatExportDownload{Reader: archive.File, archive: archive, cleanup: func() { releases.Add(1) }}
	response.expireAfter(time.Hour)
	require.NoError(t, response.Close())
	require.NoError(t, response.Close())
	require.Equal(t, int32(1), releases.Load())
	_, err = os.Stat(path)
	require.ErrorIs(t, err, os.ErrNotExist)
	_, err = os.Stat(spool)
	require.ErrorIs(t, err, os.ErrNotExist)
}

func TestChatExportPureResponseExpiryRemovesRetainedArchive(t *testing.T) {
	archive, err := newChatExportArchive(time.Now(), chatExportRequest{Scope: "all"})
	require.NoError(t, err)
	released := make(chan struct{})
	response := &chatExportDownload{Reader: archive.File, archive: archive, cleanup: func() { close(released) }}
	response.expireAfter(time.Millisecond)
	select {
	case <-released:
	case <-time.After(time.Second):
		t.Fatal("stream expiry did not release its archive")
	}
	_, err = os.Stat(archive.File.Name())
	require.ErrorIs(t, err, os.ErrNotExist)
}

// The real Redis fixture is explicitly scheduled separately from Pure tests.
// It touches only unique owner-bound control keys and never flushes a database.
func TestChatExportRedisCancellationWinsFinalPreparationRace(t *testing.T) {
	url := os.Getenv("TEST_REDIS_URL")
	if url == "" {
		t.Skip("TEST_REDIS_URL required for the real Redis transition test")
	}
	options, err := redis.ParseURL(url)
	require.NoError(t, err)
	client := redis.NewClient(options)
	t.Cleanup(func() { _ = client.Close() })
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	key := chatExportJobKey(uuid.New(), uuid.New(), uuid.New())
	t.Cleanup(func() {
		cleanup, stop := context.WithTimeout(context.Background(), time.Second)
		defer stop()
		_ = client.Del(cleanup, key).Err()
	})
	require.NoError(t, client.Set(ctx, key, "running", time.Minute).Err())
	// Reauthorization has completed. Cancellation arrives before the final
	// delivery claim, deliberately without waiting for the 500 ms watcher.
	accepted, err := client.Eval(ctx, chatExportCancelScript, []string{key}).Int()
	require.NoError(t, err)
	require.Equal(t, 1, accepted)
	claimed, err := client.Eval(ctx, chatExportTransitionScript, []string{key}, "running", "delivering").Int()
	require.NoError(t, err)
	require.Zero(t, claimed)
	_, err = client.Eval(ctx, chatExportTransitionScript, []string{key}, "running", "finished").Result()
	require.NoError(t, err)
	state, err := client.Get(ctx, key).Result()
	require.NoError(t, err)
	require.Equal(t, "cancelled", state)
	// The inverse ordering truthfully declines cancellation once bytes belong
	// to the response, and cleanup cannot overwrite that delivery state.
	require.NoError(t, client.Set(ctx, key, "running", time.Minute).Err())
	claimed, err = client.Eval(ctx, chatExportTransitionScript, []string{key}, "running", "delivering").Int()
	require.NoError(t, err)
	require.Equal(t, 1, claimed)
	accepted, err = client.Eval(ctx, chatExportCancelScript, []string{key}).Int()
	require.NoError(t, err)
	require.Zero(t, accepted)
	_, err = client.Eval(ctx, chatExportTransitionScript, []string{key}, "running", "finished").Result()
	require.NoError(t, err)
	state, err = client.Get(ctx, key).Result()
	require.NoError(t, err)
	require.Equal(t, "delivering", state)
}

func TestChatExportPureScopeValidation(t *testing.T) {
	key := "whatsapp:" + uuid.NewString() + ":6163636f756e74"
	tests := []struct {
		name  string
		req   chatExportRequest
		valid bool
	}{
		{"all", chatExportRequest{Scope: "all"}, true},
		{"selected", chatExportRequest{Scope: "selected", Selected: []string{key}}, true},
		{"empty selection", chatExportRequest{Scope: "selected"}, false},
		{"duplicate", chatExportRequest{Scope: "selected", Selected: []string{key, key}}, false},
		{"forged key", chatExportRequest{Scope: "selected", Selected: []string{"whatsapp:x:../secrets"}}, false},
		{"invalid scope", chatExportRequest{Scope: "loaded_page"}, false},
		{"invalid account", chatExportRequest{Scope: "all", Account: "channel:other"}, false},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			err := test.req.validate()
			if test.valid {
				require.NoError(t, err)
			} else {
				require.Error(t, err)
			}
		})
	}
	req := chatExportRequest{Scope: "all", Search: "old", Tags: []string{"old"}, Unread: true, Assigned: "me", Account: "whatsapp:6163636f756e74"}
	require.NoError(t, req.validate())
	require.Empty(t, req.Search)
	require.Empty(t, req.Tags)
	require.False(t, req.Unread)
	require.Empty(t, req.Assigned)
	require.NotEmpty(t, req.Account)
}

func TestChatExportPureWhatsAppAccountCharacters(t *testing.T) {
	// The picker and PostgreSQL both encode the original UTF-8 bytes as hex.
	for _, tc := range []struct {
		name    string
		encoded string
		valid   bool
	}{
		{"ASCII boundary", strings.Repeat("61", 100), true},
		{"forty Chinese characters", strings.Repeat("e58cbb", 40), true},
		{"four-byte character boundary", strings.Repeat("f09f9982", 100), true},
		{"overlong ASCII name", strings.Repeat("61", 101), false},
		{"overlong multibyte name", strings.Repeat("e58cbb", 101), false},
		{"invalid UTF-8", "61ff", false},
		{"embedded NUL", "610062", false},
		{"empty name", "", false},
		{"malformed hex", "e58cb", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			group := "whatsapp:" + uuid.NewString() + ":" + tc.encoded
			for field, req := range map[string]chatExportRequest{
				"account filter":        {Scope: "filtered", Account: "whatsapp:" + tc.encoded},
				"selected conversation": {Scope: "selected", Selected: []string{group}},
				"page cursor":           {Scope: "filtered", After: group},
			} {
				t.Run(field, func(t *testing.T) {
					if tc.valid {
						require.NoError(t, req.validate())
					} else {
						require.Error(t, req.validate())
					}
				})
			}
		})
	}
}

func TestChatExportPureDeliveryLabels(t *testing.T) {
	for _, test := range []struct {
		row  chatExportRow
		want string
	}{
		{chatExportRow{Direction: "incoming", Status: "read"}, "received"},
		{chatExportRow{Direction: "outgoing", Status: "failed", Forwarded: true}, "failed"},
		{chatExportRow{Direction: "outgoing", Status: "pending", ForwardPhase: "provider"}, "unconfirmed: may have been sent"},
		{chatExportRow{Direction: "outgoing", Status: "pending", ForwardPhase: "queued"}, "queued: delivery not confirmed"},
		{chatExportRow{Direction: "outgoing", Status: "pending", AIPhase: "uncertain"}, "unconfirmed: may have been sent"},
		{chatExportRow{Direction: "outgoing", Status: "pending"}, "pending: delivery not confirmed"},
		{chatExportRow{Direction: "outgoing", Status: "pending", AIPhase: automaticAIDispatchStateDispatching}, "unconfirmed: may have been sent"},
		{chatExportRow{Direction: "outgoing", Status: "failed", MissingReceipt: true}, "unconfirmed: may have been sent"},
		{chatExportRow{Direction: "outgoing", Status: "failed", AIPhase: automaticAIDispatchStateRejected}, "failed"},
		{chatExportRow{Direction: "outgoing", Status: "failed", ForwardPhase: forwardDispatchProvider}, "failed"},
		{chatExportRow{Direction: "outgoing", Status: "delivered", AIPhase: automaticAIDispatchStateUncertain}, "delivered"},
		{chatExportRow{Direction: "outgoing", Status: "delivered"}, "delivered"},
	} {
		require.Equal(t, test.want, chatExportDelivery(test.row))
	}
}

func TestChatExportPureUncertainSettlement(t *testing.T) {
	_, lost := normalizeOutgoingProviderResult("", nil)
	require.ErrorIs(t, lost, errOutgoingProviderReceiptMissing)
	contactID := uuid.New()
	row := chatExportRow{
		ID: uuid.New(), ContactID: contactID, GroupKey: "inbox:" + contactID.String(),
		CreatedAt: time.Now().UTC(), Direction: "outgoing",
		Status: string(outgoingMessageResultStatus(lost)), AIPhase: automaticAIDispatchStateUncertain,
	}
	archive, err := newChatExportArchive(row.CreatedAt, chatExportRequest{Scope: "all"})
	require.NoError(t, err)
	defer archive.cleanup()
	require.NoError(t, archive.add(row, nil, false))
	require.NoError(t, archive.finish())
	z, err := zip.OpenReader(archive.File.Name())
	require.NoError(t, err)
	defer z.Close()
	data, err := fs.ReadFile(&z.Reader, "messages.jsonl")
	require.NoError(t, err)
	var record chatExportMessage
	require.NoError(t, json.Unmarshal(data, &record))
	require.Equal(t, "failed", record.StoredStatus)
	require.Equal(t, "unconfirmed: may have been sent", record.Delivery)
	transcript, err := fs.ReadFile(&z.Reader, "transcripts/00001-"+contactID.String()+".txt")
	require.NoError(t, err)
	require.Contains(t, string(transcript), " OUTGOING · unconfirmed: may have been sent\nMessage: "+row.ID.String())
}

func TestChatExportPureLegacyIngestionTimeIsNotInvented(t *testing.T) {
	at := time.Now().UTC()
	record := chatExportRecord(chatExportRow{CreatedAt: at, EffectiveIngestedAt: at}, nil)
	require.Nil(t, record.IngestedAt)
	require.Equal(t, "unavailable_provider_time_used_for_ordering", record.IngestionTimeSource)
	record = chatExportRecord(chatExportRow{CreatedAt: at, EffectiveIngestedAt: at, IngestedAt: &at}, nil)
	require.NotNil(t, record.IngestedAt)
	require.Equal(t, "stored", record.IngestionTimeSource)
	require.True(t, record.IngestedAt.Equal(at))
}

func TestChatExportPureRecordedTimes(t *testing.T) {
	created := time.Date(2026, 12, 3, 4, 24, 0, 0, time.UTC)
	saved := created.Add(54 * time.Minute)
	for _, tc := range []struct {
		name     string
		ingested *time.Time
	}{
		{"separate_creation_and_ingestion", &saved},
		{"historical_ingestion_unknown", nil},
	} {
		t.Run(tc.name, func(t *testing.T) {
			contact := uuid.New()
			row := chatExportRow{ID: uuid.New(), ContactID: contact, GroupKey: "inbox:" + contact.String(),
				Channel: "whatsapp", Direction: "incoming", CreatedAt: created, IngestedAt: tc.ingested}
			a, err := newChatExportArchive(saved, chatExportRequest{Scope: "all"})
			require.NoError(t, err)
			defer a.cleanup()
			require.NoError(t, a.add(row, nil, false))
			require.NoError(t, a.finish())
			z, err := zip.OpenReader(a.File.Name())
			require.NoError(t, err)
			defer z.Close()
			raw, err := fs.ReadFile(&z.Reader, "messages.jsonl")
			require.NoError(t, err)
			var record map[string]any
			require.NoError(t, json.Unmarshal(raw, &record))
			assert.Equal(t, created.Format(time.RFC3339Nano), record["provider_timestamp"])
			assert.Equal(t, "message_created_at", record["provider_timestamp_source"])

			txt, err := fs.ReadFile(&z.Reader, "transcripts/00001-"+contact.String()+".txt")
			require.NoError(t, err)
			assert.Contains(t, string(txt), "Message times use the stored creation time.")
			if tc.ingested == nil {
				assert.NotContains(t, record, "ingested_at")
				assert.NotContains(t, string(txt), "Saved by ReReply:")
			} else {
				assert.Equal(t, saved.Format(time.RFC3339Nano), record["ingested_at"])
				assert.Contains(t, string(txt), "Saved by ReReply: "+saved.Format(time.RFC3339Nano))
			}
		})
	}
}

func TestChatExportPureArchiveCompleteAndRedacted(t *testing.T) {
	snapshot := time.Date(2026, 10, 26, 12, 0, 0, 0, time.UTC)
	archive, err := newChatExportArchive(snapshot, chatExportRequest{Scope: "all"})
	require.NoError(t, err)
	defer archive.cleanup()
	contact := uuid.New()
	ids := map[uuid.UUID]bool{}
	for i := 0; i < 245; i++ {
		id := uuid.New()
		ids[id] = true
		row := chatExportRow{ID: id, ContactID: contact, GroupKey: "inbox:" + contact.String(), AccountKey: "channel:" + contact.String(), ContactName: "../../patient", AccountName: "Clinical inbox", Channel: "email", Direction: "outgoing", Status: "pending", CreatedAt: snapshot, EffectiveIngestedAt: snapshot, Content: "Hello 世界\nSecond line", TemplateName: "welcome", ForwardPhase: "provider"}
		if i >= 121 {
			row.GroupKey = "whatsapp:" + contact.String() + ":6163636f756e74"
		}
		parts := []models.MessagePart{{Type: models.MessagePartTypeDocument, Filename: "../report.pdf", MimeType: "application/pdf", Caption: "Résumé", MediaURL: "https://private.example/a?signature=SECRET", StorageKey: "tenant/private/key", Payload: models.JSONB{"access_token": "SECRET"}}}
		require.NoError(t, archive.add(row, parts, false))
	}
	require.NoError(t, archive.finish())
	reader, err := zip.OpenReader(archive.File.Name())
	require.NoError(t, err)
	defer reader.Close()
	var manifest chatExportManifest
	var records []chatExportMessage
	transcripts := 0
	var contentBytes int64
	for _, file := range reader.File {
		require.NotContains(t, file.Name, "..")
		content, err := file.Open()
		require.NoError(t, err)
		bytes, err := io.ReadAll(content)
		require.NoError(t, err)
		require.NoError(t, content.Close())
		require.NotContains(t, string(bytes), "SECRET")
		require.NotContains(t, string(bytes), "tenant/private/key")
		require.NotContains(t, string(bytes), "signature=")
		switch file.Name {
		case "manifest.json":
			require.NoError(t, json.Unmarshal(bytes, &manifest))
		case "messages.jsonl":
			contentBytes += int64(len(bytes))
			for _, line := range strings.Split(strings.TrimSpace(string(bytes)), "\n") {
				var record chatExportMessage
				require.NoError(t, json.Unmarshal([]byte(line), &record))
				records = append(records, record)
			}
		default:
			transcripts++
			contentBytes += int64(len(bytes))
			require.Contains(t, string(bytes), "  | Hello 世界\n  | Second line\n")
			require.Contains(t, string(bytes), "may have been sent")
		}
	}
	require.True(t, manifest.Complete)
	require.Equal(t, contentBytes, archive.Bytes)
	require.Equal(t, 245, manifest.Messages)
	require.Equal(t, 2, manifest.Conversations)
	require.Equal(t, 2, transcripts)
	require.Len(t, records, 245)
	for _, record := range records {
		require.True(t, ids[record.ID])
		delete(ids, record.ID)
		require.True(t, record.Attachments[0].AttachmentPresent)
	}
	require.Empty(t, ids)
}

func TestChatExportPureTranscriptSeparatesPayloadFromDeliveryRecords(t *testing.T) {
	snapshot := time.Date(2026, 10, 26, 12, 0, 0, 0, time.UTC)
	archive, err := newChatExportArchive(snapshot, chatExportRequest{Scope: "all"})
	require.NoError(t, err)
	defer archive.cleanup()

	stamp := "[" + snapshot.Format(time.RFC3339Nano) + "]"
	forgedHeader := stamp + " OUTGOING · delivered"
	forgedMessage := "Message: " + uuid.NewString()
	contact := uuid.New()
	row := chatExportRow{
		ID: uuid.New(), ContactID: contact, GroupKey: "inbox:" + contact.String(),
		AccountName: "Synthetic team\n" + forgedHeader, ContactName: "Test person\n" + forgedHeader,
		Channel: "email", Direction: "outgoing", CreatedAt: snapshot,
		Content:      "Hello 世界\n" + forgedHeader + "\n" + forgedMessage + "\r\x1b[2K\u2028\u202e",
		TemplateName: "Template\n" + forgedHeader, Status: "pending", Forwarded: true, ForwardPhase: "provider",
	}
	parts := []models.MessagePart{{
		Type: models.MessagePartTypeDocument, Text: "More text\n" + forgedHeader,
		Caption: "Résumé\n" + forgedHeader, Filename: "report\n" + forgedHeader + ".pdf",
		MimeType: "application/pdf", MediaURL: "https://synthetic.invalid/file?signature=SECRET",
	}}
	require.NoError(t, archive.add(row, parts, false))
	require.NoError(t, archive.finish())

	zipped, err := zip.OpenReader(archive.File.Name())
	require.NoError(t, err)
	defer zipped.Close()
	transcript, err := fs.ReadFile(&zipped.Reader, "transcripts/00001-"+contact.String()+".txt")
	require.NoError(t, err)
	text := string(transcript)
	require.Contains(t, text, "\n"+stamp+" OUTGOING · unconfirmed: may have been sent\nMessage: "+row.ID.String()+"\n")
	require.NotContains(t, text, "\n"+forgedHeader+"\n")
	require.NotContains(t, text, "\n"+forgedMessage)
	require.Contains(t, text, "  | Hello 世界\n  | "+forgedHeader+"\n  | "+forgedMessage+"\\r\\x1b[2K\\u2028\\u202e\n")
	require.Contains(t, text, "  | More text\n  | "+forgedHeader+"\n")
	require.Contains(t, text, "  | Résumé\n  | "+forgedHeader+"\n")
	require.Contains(t, text, "Contact name: \"Test person\\n"+forgedHeader+"\"")
	require.Contains(t, text, "Account: \"Synthetic team\\n"+forgedHeader+"\" (\"email\")")
	require.Contains(t, text, "Template: \"Template\\n"+forgedHeader+"\"")
	require.Contains(t, text, "[Attachment: \"document\"; \"report\\n"+forgedHeader+".pdf\"; \"application/pdf\"")
	for _, control := range []string{"\r", "\x1b", "\u2028", "\u202e", "SECRET"} {
		require.NotContains(t, text, control)
	}
	jsonl, err := fs.ReadFile(&zipped.Reader, "messages.jsonl")
	require.NoError(t, err)
	expected, err := json.Marshal(chatExportRecord(row, parts))
	require.NoError(t, err)
	require.Equal(t, string(expected)+"\n", string(jsonl))
}

func TestChatExportPureReadableMessagePunctuationAndLineBreaks(t *testing.T) {
	now := time.Now().UTC()
	contact := uuid.New()
	// Join controls form visible emoji and words. Nonbreaking spaces keep a value with its unit.
	const messageLine = "👩\u200d⚕️ · 12\u202fh"
	const captionLine = "می\u200cروم · 10\u00a0mg"
	body := "When it says \"ready\", open C:\\Team\\Résumé.\r\nSecond line\r\n" + messageLine + "\r\n"
	caption := "Folder \"2026\" on C:\\Photos\r\nOne photo\r\n" + captionLine
	row := chatExportRow{ID: uuid.New(), ContactID: contact, GroupKey: "inbox:" + contact.String(),
		Direction: "incoming", MessageType: "text", Content: body, CreatedAt: now}
	parts := []models.MessagePart{{Type: models.MessagePartTypeImage, Caption: caption}}
	archive, err := newChatExportArchive(now, chatExportRequest{Scope: "all"})
	require.NoError(t, err)
	defer archive.cleanup()
	require.NoError(t, archive.add(row, parts, false))
	require.NoError(t, archive.finish())
	z, err := zip.OpenReader(archive.File.Name())
	require.NoError(t, err)
	defer z.Close() //nolint:errcheck
	transcript, err := fs.ReadFile(&z.Reader, "transcripts/00001-"+contact.String()+".txt")
	require.NoError(t, err)
	assert.Contains(t, string(transcript), "  | When it says \"ready\", open C:\\Team\\Résumé.\n  | Second line\n  | "+messageLine+"\n  | \n")
	assert.Contains(t, string(transcript), "  | Folder \"2026\" on C:\\Photos\n  | One photo\n  | "+captionLine+"\n")
	raw, err := fs.ReadFile(&z.Reader, "messages.jsonl")
	require.NoError(t, err)
	var record chatExportMessage
	require.NoError(t, json.Unmarshal(raw, &record))
	require.Equal(t, body, record.Text)
	require.Len(t, record.Attachments, 1)
	require.Equal(t, caption, record.Attachments[0].Caption)
}

func TestChatExportPureVisibleReactions(t *testing.T) {
	contact := uuid.New()
	message := models.Message{BaseModel: models.BaseModel{ID: uuid.New()}, ContactID: contact, Content: "Ready?",
		Metadata: models.JSONB{"reactions": []any{
			map[string]any{"emoji": "👍", "from_phone": "PRIVATE_PHONE"},
			map[string]any{"emoji": "👩‍⚕️", "from_user": "PRIVATE_USER"},
			map[string]any{"emoji": "👍", "from_phone": "PRIVATE_SECOND"},
		}}}
	shown := (&App{}).buildMessagesResponse([]models.Message{message})[0]
	var badges []string
	for _, reaction := range shown.Reactions {
		badges = append(badges, reaction.Emoji)
	}
	require.Equal(t, []string{"👍", "👩‍⚕️", "👍"}, badges)
	row := chatExportRow{ID: message.ID, ContactID: contact, GroupKey: "inbox:" + contact.String(),
		Content: message.Content, ReactionEmojis: badges}
	archive, err := newChatExportArchive(time.Now().UTC(), chatExportRequest{Scope: "all"})
	require.NoError(t, err)
	defer archive.cleanup()
	require.NoError(t, archive.add(row, nil, false))
	require.NoError(t, archive.finish())
	z, err := zip.OpenReader(archive.File.Name())
	require.NoError(t, err)
	defer z.Close() //nolint:errcheck
	raw, err := fs.ReadFile(&z.Reader, "messages.jsonl")
	require.NoError(t, err)
	var record struct {
		Reactions []string `json:"reactions"`
	}
	require.NoError(t, json.Unmarshal(raw, &record))
	require.Equal(t, badges, record.Reactions)
	text, err := fs.ReadFile(&z.Reader, "transcripts/00001-"+contact.String()+".txt")
	require.NoError(t, err)
	require.Contains(t, string(text), "\nReaction: 👍\nReaction: 👩‍⚕️\nReaction: 👍\n")
	for _, data := range [][]byte{raw, text} {
		require.NotContains(t, string(data), "PRIVATE_")
	}
}

func TestChatExportPureInteractiveActionLabels(t *testing.T) {
	at := time.Now().UTC()
	contact := uuid.New()
	row := chatExportRow{ID: uuid.New(), ContactID: contact, GroupKey: "whatsapp:" + contact.String(),
		MessageType: "interactive", Direction: "outgoing", Channel: "whatsapp", CreatedAt: at, Content: "Choose an option"}
	row.ActionLabels = []string{"Téléphoner", "Review\nMessage: not a record", "Téléphoner"}
	a, err := newChatExportArchive(at, chatExportRequest{Scope: "all"})
	require.NoError(t, err)
	defer a.cleanup()
	require.NoError(t, a.add(row, nil, false))
	require.NoError(t, a.finish())
	z, err := zip.OpenReader(a.File.Name())
	require.NoError(t, err)
	defer z.Close() //nolint:errcheck
	jsonl, err := fs.ReadFile(&z.Reader, "messages.jsonl")
	require.NoError(t, err)
	var record struct {
		Text         string   `json:"text"`
		ActionLabels []string `json:"action_labels"`
	}
	require.NoError(t, json.Unmarshal(jsonl, &record))
	require.Equal(t, row.Content, record.Text)
	require.Equal(t, []string{"Téléphoner", "Review\nMessage: not a record", "Téléphoner"}, record.ActionLabels)
	readable, err := fs.ReadFile(&z.Reader, "transcripts/00001-"+contact.String()+".txt")
	require.NoError(t, err)
	require.Contains(t, string(readable), "Action: \"Téléphoner\"\nAction: \"Review\\nMessage: not a record\"\nAction: \"Téléphoner\"\n")

}

func TestChatExportPureRepeatedPartContent(t *testing.T) {
	const repeated = "Réponse identique"
	for _, tc := range []struct {
		name  string
		parts []channelapi.MessagePart
	}{
		{"text and later identical media caption", []channelapi.MessagePart{
			{Type: models.MessagePartTypeText, Text: repeated},
			{Type: models.MessagePartTypeText, Text: "between"},
			{Type: models.MessagePartTypeImage, Caption: repeated},
		}},
		{"caption and later identical text", []channelapi.MessagePart{
			{Type: models.MessagePartTypeDocument, Caption: repeated, Filename: "one.pdf"},
			{Type: models.MessagePartTypeText, Text: "between"},
			{Type: models.MessagePartTypeText, Text: repeated},
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			at := time.Now().UTC()
			org, contact, id := uuid.New(), uuid.New(), uuid.New()
			conversation := &models.InboxConversation{BaseModel: models.BaseModel{ID: uuid.New()}, ContactID: contact,
				ChannelAccount: &models.ChannelAccount{Name: "Test team"}}
			message := legacyMessageFromParts(org, conversation, id, models.DirectionIncoming, tc.parts, at)
			parts := persistentMessageParts(org, conversation.ID, id, tc.parts)
			row := chatExportRow{ID: id, ContactID: contact, GroupKey: "inbox:" + conversation.ID.String(),
				Channel: "whatsapp", Direction: string(message.Direction), MessageType: string(message.MessageType),
				CreatedAt: at, Content: message.Content}
			require.Equal(t, repeated, row.Content)
			archive, err := newChatExportArchive(at, chatExportRequest{Scope: "all"})
			require.NoError(t, err)
			defer archive.cleanup()
			require.NoError(t, archive.add(row, parts, false))
			require.NoError(t, archive.finish())
			z, err := zip.OpenReader(archive.File.Name())
			require.NoError(t, err)
			defer z.Close() //nolint:errcheck
			raw, err := fs.ReadFile(&z.Reader, "messages.jsonl")
			require.NoError(t, err)
			var record chatExportMessage
			require.NoError(t, json.Unmarshal(raw, &record))
			require.Len(t, record.Attachments, len(tc.parts))
			expected := []string{repeated, "between", repeated}
			for index, part := range record.Attachments {
				require.Equal(t, expected[index], part.Text+part.Caption)
			}
			raw, err = fs.ReadFile(&z.Reader, "transcripts/00001-"+contact.String()+".txt")
			require.NoError(t, err)
			var body []string
			for _, line := range strings.Split(string(raw), "\n") {
				if value, ok := strings.CutPrefix(line, "  | "); ok {
					body = append(body, value)
				}
			}
			require.Equal(t, expected, body)
		})
	}
}

func TestChatExportPureReplyIndicator(t *testing.T) {
	parent := uuid.New()
	for _, tc := range []struct {
		name   string
		flag   bool
		target *uuid.UUID
		want   bool
	}{
		{"ordinary message", false, nil, false},
		{"external reply without a local parent", true, nil, true},
		{"linked reply", true, &parent, true},
		{"older target without a flag", false, &parent, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			contact := uuid.New()
			archive, err := newChatExportArchive(time.Now(), chatExportRequest{Scope: "all"})
			require.NoError(t, err)
			defer archive.cleanup()
			row := chatExportRow{ID: uuid.New(), ContactID: contact, GroupKey: "inbox:" + contact.String(),
				CreatedAt: time.Now(), IsReply: tc.flag, ReplyToMessageID: tc.target}
			require.NoError(t, archive.add(row, nil, false))
			require.NoError(t, archive.finish())
			z, err := zip.OpenReader(archive.File.Name())
			require.NoError(t, err)
			defer z.Close()
			body, err := fs.ReadFile(&z.Reader, "messages.jsonl")
			require.NoError(t, err)
			var record struct {
				IsReply bool       `json:"is_reply"`
				ReplyTo *uuid.UUID `json:"reply_to_id"`
			}
			require.NoError(t, json.Unmarshal(body, &record))
			require.Equal(t, tc.want, record.IsReply)
			require.Equal(t, tc.target, record.ReplyTo)
			transcript, err := fs.ReadFile(&z.Reader, "transcripts/00001-"+contact.String()+".txt")
			require.NoError(t, err)
			switch {
			case tc.target != nil:
				require.Contains(t, string(transcript), "\nReply to: "+tc.target.String()+"\n")
			case tc.want:
				require.Contains(t, string(transcript), "\nReply target unavailable\n")
			default:
				require.NotContains(t, string(transcript), "\nReply")
			}
		})
	}
}

func TestChatExportPureMediaWithoutStoredFiles(t *testing.T) {
	for _, tc := range []struct {
		name, kind, mime string
		part             *models.MessagePart
		expectAttachment bool
		expectedText     []string
	}{
		{"legacy photo", "image", "", nil, true, []string{"[Attachment: \"image\"", "no stored media reference"}},
		{"legacy audio MIME only", "audio", "audio/ogg", nil, true, []string{"\"audio/ogg\"", "no stored media reference"}},
		{"failed document part", "document", "", &models.MessagePart{
			Type: models.MessagePartTypeDocument, Status: models.MessagePartStatusFailed,
			Caption: "Scanned receipt", MimeType: "application/pdf", SizeBytes: 1234,
		}, true, []string{"  | Scanned receipt", "\"application/pdf\"", "1234 bytes", "status: \"failed\"", "no stored media reference"}},
		{"pending video part", "video", "", &models.MessagePart{
			Type: models.MessagePartTypeVideo, Status: models.MessagePartStatusPending,
		}, true, []string{"[Attachment: \"video\"", "status: \"pending\"", "no stored media reference"}},
		{"ordinary text", "text", "", nil, false, []string{"Message: "}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			at := time.Now().UTC()
			archive, err := newChatExportArchive(at, chatExportRequest{Scope: "all"})
			require.NoError(t, err)
			defer archive.cleanup()
			contact := uuid.New()
			row := chatExportRow{ID: uuid.New(), ContactID: contact, GroupKey: "inbox:" + contact.String(),
				MessageType: tc.kind, Direction: "incoming", CreatedAt: at, MediaMimeType: tc.mime}
			var parts []models.MessagePart
			if tc.part != nil {
				parts = append(parts, *tc.part)
			}
			require.NoError(t, archive.add(row, parts, false))
			require.NoError(t, archive.finish())
			zipped, err := zip.OpenReader(archive.File.Name())
			require.NoError(t, err)
			defer zipped.Close() //nolint:errcheck
			text, err := fs.ReadFile(&zipped.Reader, "transcripts/00001-"+contact.String()+".txt")
			require.NoError(t, err)
			jsonl, err := fs.ReadFile(&zipped.Reader, "messages.jsonl")
			require.NoError(t, err)
			var record chatExportMessage
			require.NoError(t, json.Unmarshal(jsonl, &record))
			if tc.expectAttachment {
				require.Len(t, record.Attachments, 1)
				require.Equal(t, tc.kind, record.Attachments[0].Type)
				require.False(t, record.Attachments[0].AttachmentPresent)
			} else {
				require.Empty(t, record.Attachments)
				require.NotContains(t, string(text), "[Attachment:")
			}
			for _, expected := range tc.expectedText {
				require.Contains(t, string(text), expected)
			}
			require.NotContains(t, string(text), "; 0 bytes")
		})
	}
}

func TestChatExportPureConversationHeadingFitsContentLimit(t *testing.T) {
	snapshot := time.Now().UTC()
	contact := uuid.New()
	row := chatExportRow{
		ID: uuid.New(), ContactID: contact, GroupKey: "inbox:" + contact.String(),
		ContactName: "Zoë", AccountName: "Service\nDesk", Channel: "email",
		CreatedAt: snapshot, Direction: "incoming", Content: "Two\nlines",
	}
	newArchive := func(t *testing.T) *chatExportArchive {
		t.Helper()
		archive, err := newChatExportArchive(snapshot, chatExportRequest{Scope: "all"})
		require.NoError(t, err)
		t.Cleanup(archive.cleanup)
		return archive
	}
	sample := newArchive(t)
	require.NoError(t, sample.add(row, nil, false))
	require.NoError(t, sample.finish())
	zipped, err := zip.OpenReader(sample.File.Name())
	require.NoError(t, err)
	t.Cleanup(func() { _ = zipped.Close() })
	transcript, err := fs.ReadFile(&zipped.Reader, "transcripts/00001-"+contact.String()+".txt")
	require.NoError(t, err)
	jsonl, err := fs.ReadFile(&zipped.Reader, "messages.jsonl")
	require.NoError(t, err)
	size := int64(len(transcript) + len(jsonl))

	t.Run("exact fit", func(t *testing.T) {
		archive := newArchive(t)
		archive.Bytes = chatExportMaxBytes - size
		require.NoError(t, archive.add(row, nil, false))
		require.Equal(t, chatExportMaxBytes, archive.Bytes)
		require.NoError(t, archive.finish())
	})
	t.Run("one byte over", func(t *testing.T) {
		archive := newArchive(t)
		before := chatExportMaxBytes - size + 1
		archive.Bytes = before
		require.ErrorIs(t, archive.add(row, nil, false), errChatExportTooLarge)
		require.Equal(t, before, archive.Bytes)
		require.Empty(t, archive.IDs)
		require.Zero(t, archive.Manifest.Conversations)
		spool, err := archive.JSONL.Stat()
		require.NoError(t, err)
		require.Zero(t, spool.Size())
	})
}

func TestChatExportPureLimitAndCleanup(t *testing.T) {
	archive, err := newChatExportArchive(time.Now(), chatExportRequest{Scope: "all"})
	require.NoError(t, err)
	path := archive.File.Name()
	spool := archive.JSONL.Name()
	archive.Bytes = chatExportMaxBytes
	err = archive.add(chatExportRow{ID: uuid.New(), ContactID: uuid.New(), GroupKey: "test", Content: "one more byte"}, nil, false)
	require.ErrorIs(t, err, errChatExportTooLarge)
	require.False(t, archive.Manifest.Complete)
	archive.cleanup()
	_, err = os.Stat(path)
	require.True(t, os.IsNotExist(err))
	_, err = os.Stat(spool)
	require.True(t, os.IsNotExist(err))
}

func TestChatExportPureCancelledBeforeReader(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	var app App
	require.ErrorIs(t, app.buildChatExport(ctx, uuid.New(), uuid.New(), chatExportRequest{}, chatExportAccess{}, nil), context.Canceled)
}

func TestChatExportPureQueryFencesAndKeyset(t *testing.T) {
	db, err := gorm.Open(postgres.New(postgres.Config{DSN: "host=127.0.0.1 user=unused dbname=unused", PreferSimpleProtocol: true}), &gorm.Config{DryRun: true, DisableAutomaticPing: true})
	require.NoError(t, err)
	app := App{DB: db}
	org, user := uuid.New(), uuid.New()
	key := "inbox:" + uuid.NewString()
	req := chatExportRequest{Scope: "selected", Selected: []string{key}, Account: "channel:" + uuid.NewString()}
	q := app.chatExportQuery(org, user, req, chatExportAccess{CurrentConversationOnly: true}).Select(chatExportRowSelect, errOutgoingProviderReceiptMissing.Error()).Where("("+chatExportGroupSQL+", COALESCE(m.ingested_at,m.created_at), m.id) > (?, ?, ?)", key, time.Now(), uuid.New()).Order(chatExportGroupSQL + ", COALESCE(m.ingested_at,m.created_at), m.id").Limit(chatExportBatchSize).Find(&[]chatExportRow{})
	require.NoError(t, q.Error)
	statement := q.Statement.SQL.String()
	for _, needle := range []string{"c.organization_id = m.organization_id", "ic.contact_id = m.contact_id", "ca.organization_id = m.organization_id", "m.organization_id =", "m.deleted_at IS NULL", "atx.agent_id =", "m.created_at >= GREATEST", "m.id) >", "LIMIT"} {
		require.Contains(t, statement, needle)
	}
	require.NotContains(t, strings.ToUpper(statement), " OFFSET ")
	require.NotContains(t, statement, "m.*")
	require.NotRegexp(t, `(?i)(?:SELECT|,)\s*m\.metadata\s*(?:,|AS\s|FROM\s)`, statement)
	require.Contains(t, statement, "m.is_reply")
	require.Contains(t, statement, "jsonb_exists(m.metadata,'forwarded_from')")
	require.Contains(t, statement, "m.metadata->>'automatic_ai_dispatch_state' AS ai_phase")
	require.Equal(t, "ai_phase", q.Statement.Schema.FieldsByName["AIPhase"].DBName)
	require.Contains(t, statement, "COALESCE(m.error_message,'') = $1) AS missing_receipt")
	require.Equal(t, errOutgoingProviderReceiptMissing.Error(), q.Statement.Vars[0])
	require.Contains(t, statement, "meta_legacy")
}
