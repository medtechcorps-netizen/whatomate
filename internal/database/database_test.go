package database_test

import (
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/shridarpatil/whatomate/internal/config"
	"github.com/shridarpatil/whatomate/internal/database"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"gorm.io/gorm"
)

// cleanAll truncates every table so each test starts with a blank slate.
func cleanAll(t *testing.T, db *gorm.DB) {
	t.Helper()
	testutil.TruncateTables(db)
}

func TestBackfillProviderIntegrationBindingsRestoresLegacyThreadsAppID(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)
	organization := testutil.CreateTestOrganization(t, db)
	legacy := models.ProviderIntegration{
		BaseModel:      models.BaseModel{ID: uuid.New()},
		OrganizationID: organization.ID,
		Provider:       "threads",
		Enabled:        false,
		Config:         models.JSONB{"app_id": "1553429782494481"},
		CredentialData: models.JSONB{},
	}
	require.NoError(t, db.Create(&legacy).Error)
	require.Nil(t, legacy.ThreadsAppID)

	require.NoError(t, database.BackfillProviderIntegrationBindings(db))
	require.NoError(t, db.First(&legacy, "id = ?", legacy.ID).Error)
	require.NotNil(t, legacy.ThreadsAppID)
	assert.Equal(t, "1553429782494481", *legacy.ThreadsAppID)
}

func TestPrepareMetaInstagramDeletionJournalTenantUpgradesExactGlobalSchema(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)
	require.NoError(t, database.RemoveTenantRLS(db))
	require.NoError(t, db.Migrator().DropTable(&models.MetaInstagramDataDeletionEvent{}))
	require.NoError(t, db.Exec(`
		CREATE TABLE meta_instagram_data_deletion_events (
			digest varchar(64) PRIMARY KEY,
			platform_app_id varchar(64) NOT NULL,
			authorizing_user_id varchar(64) NOT NULL,
			issued_at timestamptz NOT NULL,
			verified_at timestamptz NOT NULL,
			state varchar(24) NOT NULL DEFAULT 'verified',
			privacy_request_id uuid,
			request_number varchar(64),
			last_attempt_at timestamptz,
			completed_at timestamptz
		)
	`).Error)

	runtimeRole := "rereply_journal_upgrade_" + strings.ReplaceAll(uuid.NewString()[:8], "-", "")
	t.Cleanup(func() {
		_ = database.RemoveTenantRLS(db)
		_ = db.Exec("DROP OWNED BY " + runtimeRole).Error
		_ = db.Exec("DROP ROLE IF EXISTS " + runtimeRole).Error
		_ = db.Migrator().DropTable(&models.MetaInstagramDataDeletionEvent{})
		_ = db.AutoMigrate(&models.MetaInstagramDataDeletionEvent{})
	})

	organization := testutil.CreateTestOrganization(t, db)
	now := time.Now().UTC()
	privacyRequest := models.PrivacyRequest{
		BaseModel: models.BaseModel{ID: uuid.New()}, OrganizationID: organization.ID,
		RequestNumber: "IGDEL" + strings.ToUpper(strings.ReplaceAll(uuid.NewString(), "-", "")),
		Type:          models.PrivacyRequestTypeDeletion, Status: models.PrivacyRequestStatusInProgress,
		SubjectType: "instagram_profile", SubjectKey: "620000000000010",
		ReceivedChannel: "instagram", RequesterProfile: models.JSONB{}, RequestDetails: models.JSONB{},
		VerificationMethod: "meta_instagram_signed_request", ReceivedAt: now, DueAt: now.Add(30 * 24 * time.Hour),
	}
	require.NoError(t, db.Create(&privacyRequest).Error)
	linkedDigest := strings.Repeat("a", 64)
	unresolvedDigest := strings.Repeat("b", 64)
	require.NoError(t, db.Exec(`
		INSERT INTO meta_instagram_data_deletion_events
			(digest, platform_app_id, authorizing_user_id, issued_at, verified_at,
			 state, privacy_request_id, request_number, completed_at)
		VALUES (?, ?, ?, ?, ?, 'completed', ?, ?, ?),
		       (?, ?, ?, ?, ?, 'verified', NULL, '', NULL)
	`,
		linkedDigest, "610000000000010", "620000000000010", now.Add(-time.Minute), now,
		privacyRequest.ID, privacyRequest.RequestNumber, now,
		unresolvedDigest, "610000000000010", "620000000000011", now.Add(-time.Minute), now,
	).Error)

	require.NoError(t, database.PrepareMetaInstagramDeletionJournalTenant(db))
	require.NoError(t, database.AutoMigrate(db))

	var nullable string
	require.NoError(t, db.Raw(`
		SELECT is_nullable
		FROM information_schema.columns
		WHERE table_schema = current_schema()
		  AND table_name = 'meta_instagram_data_deletion_events'
		  AND column_name = 'organization_id'
	`).Scan(&nullable).Error)
	require.Equal(t, "NO", nullable)
	var linked models.MetaInstagramDataDeletionEvent
	require.NoError(t, db.First(&linked, "digest = ?", linkedDigest).Error)
	require.Equal(t, organization.ID, linked.OrganizationID)
	var unresolvedCount int64
	require.NoError(t, db.Model(&models.MetaInstagramDataDeletionEvent{}).
		Where("digest = ?", unresolvedDigest).Count(&unresolvedCount).Error)
	require.Zero(t, unresolvedCount)

	require.NoError(t, db.Exec(fmt.Sprintf(
		"CREATE ROLE %s NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS",
		runtimeRole,
	)).Error)
	require.NoError(t, database.ApplyTenantRLS(db, runtimeRole))
	require.NoError(t, db.Transaction(func(tx *gorm.DB) error {
		if err := tx.Exec("SET LOCAL ROLE " + runtimeRole).Error; err != nil {
			return err
		}
		var unscopedCount int64
		if err := tx.Model(&models.MetaInstagramDataDeletionEvent{}).
			Count(&unscopedCount).Error; err != nil {
			return err
		}
		require.Zero(t, unscopedCount)
		return database.WithTenant(tx, organization.ID, func(tenantDB *gorm.DB) error {
			var tenantDigests []string
			if err := tenantDB.Model(&models.MetaInstagramDataDeletionEvent{}).
				Pluck("digest", &tenantDigests).Error; err != nil {
				return err
			}
			require.Equal(t, []string{linkedDigest}, tenantDigests)
			return nil
		})
	}))
}

// --- SeedPermissionsAndRoles ---

func TestSeedPermissionsAndRoles_CreatesAllDefaultPermissions(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	err := database.SeedPermissionsAndRoles(db)
	require.NoError(t, err)

	var count int64
	db.Model(&models.Permission{}).Count(&count)

	expected := len(models.DefaultPermissions())
	assert.Equal(t, int64(expected), count, "all default permissions should be created")
}

func TestSeedPermissionsAndRoles_Idempotent(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	// Seed twice
	require.NoError(t, database.SeedPermissionsAndRoles(db))
	require.NoError(t, database.SeedPermissionsAndRoles(db))

	var count int64
	db.Model(&models.Permission{}).Count(&count)

	expected := len(models.DefaultPermissions())
	assert.Equal(t, int64(expected), count, "idempotent: count should remain the same after two seeds")
}

func TestSeedPermissionsAndRoles_PermissionsHaveResourceAndAction(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	require.NoError(t, database.SeedPermissionsAndRoles(db))

	var perms []models.Permission
	db.Find(&perms)

	for _, p := range perms {
		assert.NotEmpty(t, p.Resource, "permission resource must not be empty")
		assert.NotEmpty(t, p.Action, "permission action must not be empty")
		assert.NotEqual(t, uuid.Nil, p.ID, "permission ID must be set")
	}
}

// --- SeedSystemRolesForOrg ---

func TestSeedSystemRolesForOrg_CreatesThreeSystemRoles(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	// Need permissions first
	require.NoError(t, database.SeedPermissionsAndRoles(db))

	org := models.Organization{
		BaseModel: models.BaseModel{ID: uuid.New()},
		Name:      "Test Org",
		Settings:  models.JSONB{},
	}
	require.NoError(t, db.Create(&org).Error)

	err := database.SeedSystemRolesForOrg(db, org.ID)
	require.NoError(t, err)

	var roles []models.CustomRole
	db.Where("organization_id = ? AND is_system = ?", org.ID, true).Find(&roles)
	assert.Len(t, roles, 3, "should create admin, manager, agent roles")

	names := make(map[string]bool)
	for _, r := range roles {
		names[r.Name] = true
	}
	assert.True(t, names["admin"], "admin role should exist")
	assert.True(t, names["manager"], "manager role should exist")
	assert.True(t, names["agent"], "agent role should exist")
}

func TestSeedSystemRolesForOrg_Idempotent(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	require.NoError(t, database.SeedPermissionsAndRoles(db))

	org := models.Organization{
		BaseModel: models.BaseModel{ID: uuid.New()},
		Name:      "Idempotent Org",
		Settings:  models.JSONB{},
	}
	require.NoError(t, db.Create(&org).Error)

	require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))
	require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))

	var count int64
	db.Model(&models.CustomRole{}).Where("organization_id = ? AND is_system = ?", org.ID, true).Count(&count)
	assert.Equal(t, int64(3), count, "idempotent: still exactly 3 system roles")
}

func TestSeedSystemRolesForOrg_AgentIsDefault(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	require.NoError(t, database.SeedPermissionsAndRoles(db))

	org := models.Organization{
		BaseModel: models.BaseModel{ID: uuid.New()},
		Name:      "Default Role Org",
		Settings:  models.JSONB{},
	}
	require.NoError(t, db.Create(&org).Error)
	require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))

	var agentRole models.CustomRole
	err := db.Where("organization_id = ? AND name = ? AND is_system = ?", org.ID, "agent", true).First(&agentRole).Error
	require.NoError(t, err)
	assert.True(t, agentRole.IsDefault, "agent role should be the default role")
}

func TestSeedSystemRolesForOrg_AdminGetsDefaultPermissions(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	require.NoError(t, database.SeedPermissionsAndRoles(db))

	org := models.Organization{
		BaseModel: models.BaseModel{ID: uuid.New()},
		Name:      "Admin Perms Org",
		Settings:  models.JSONB{},
	}
	require.NoError(t, db.Create(&org).Error)
	require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))

	var adminRole models.CustomRole
	err := db.Where("organization_id = ? AND name = ? AND is_system = ?", org.ID, "admin", true).First(&adminRole).Error
	require.NoError(t, err)

	// Load permissions through the association
	var perms []models.Permission
	err = db.Model(&adminRole).Association("Permissions").Find(&perms)
	require.NoError(t, err)

	var keys []string
	for _, permission := range perms {
		keys = append(keys, permission.Resource+":"+permission.Action)
	}
	require.ElementsMatch(t, models.SystemRolePermissions()["admin"], keys)
	require.NotContains(t, keys, "chat:export")

	var export models.Permission
	require.NoError(t, db.Where("resource = ? AND action = ?", models.ResourceChat, models.ActionExport).First(&export).Error)
	// Clear leaves GORM's association statement bound to the join table.
	// Start each role operation with a fresh association.
	require.NoError(t, db.Model(&adminRole).Association("Permissions").Clear())
	require.False(t, roleHasPermission(t, db, adminRole.ID, models.ResourceChat, models.ActionRead))
	require.NoError(t, database.FixSystemRolePermissions(db))
	require.True(t, roleHasPermission(t, db, adminRole.ID, models.ResourceChat, models.ActionRead))
	require.False(t, roleHasPermission(t, db, adminRole.ID, models.ResourceChat, models.ActionExport))
	require.NoError(t, db.Model(&adminRole).Association("Permissions").Append(&export))
	require.True(t, roleHasPermission(t, db, adminRole.ID, models.ResourceChat, models.ActionExport))
	require.NoError(t, database.FixSystemRolePermissions(db))
	require.True(t, roleHasPermission(t, db, adminRole.ID, models.ResourceChat, models.ActionExport))
}

func TestSeedSystemRolesForOrg_ManagerKeepsOperationsButNotSensitiveSettings(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	require.NoError(t, database.SeedPermissionsAndRoles(db))
	org := models.Organization{
		BaseModel: models.BaseModel{ID: uuid.New()},
		Name:      "Manager Policy Org",
		Settings:  models.JSONB{},
	}
	require.NoError(t, db.Create(&org).Error)
	require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))

	var managerRole models.CustomRole
	require.NoError(t, db.Where(
		"organization_id = ? AND name = ? AND is_system = ?",
		org.ID,
		"manager",
		true,
	).First(&managerRole).Error)

	assert.True(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceSettingsGeneral, models.ActionRead,
	))
	assert.False(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceSettingsGeneral, models.ActionWrite,
	))
	assert.True(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceAccounts, models.ActionWrite,
	))
	assert.True(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceContacts, models.ActionWrite,
	))
	assert.True(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceCannedResponses, models.ActionWrite,
	))
	assert.False(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceWebhooks, models.ActionRead,
	))
	assert.False(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceCustomActions, models.ActionRead,
	))
	assert.False(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourcePrivacySettings, models.ActionRead,
	))
	assert.False(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceSupport, models.ActionRead,
	))

	var callingPermissionCount int64
	require.NoError(t, db.Model(&models.Permission{}).Where(
		"resource = ? AND action IN ?",
		models.ResourceSettingsCalling,
		[]string{models.ActionRead, models.ActionWrite},
	).Count(&callingPermissionCount).Error)
	assert.Equal(t, int64(2), callingPermissionCount, "calling settings permissions must be seeded")
}

func TestApplyManagerSettingsPolicyMigration_RunsOnceAndPreservesCustomRoles(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	require.NoError(t, database.SeedPermissionsAndRoles(db))
	org := models.Organization{
		BaseModel: models.BaseModel{ID: uuid.New()},
		Name:      "Legacy Manager Policy Org",
		Settings:  models.JSONB{},
	}
	require.NoError(t, db.Create(&org).Error)
	require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))

	var managerRole models.CustomRole
	require.NoError(t, db.Where(
		"organization_id = ? AND name = ? AND is_system = ?",
		org.ID,
		"manager",
		true,
	).First(&managerRole).Error)

	var legacyPermissions []models.Permission
	require.NoError(t, db.Where(
		"(resource = ? AND action = ?) OR (resource = ? AND action = ?) OR (resource = ? AND action = ?)",
		models.ResourceSettingsGeneral,
		models.ActionWrite,
		models.ResourceWebhooks,
		models.ActionRead,
		models.ResourcePrivacySettings,
		models.ActionWrite,
	).Find(&legacyPermissions).Error)
	require.Len(t, legacyPermissions, 3)
	require.NoError(t, db.Model(&managerRole).Association("Permissions").Append(legacyPermissions))

	customRole := testutil.CreateTestRoleExact(
		t,
		db,
		org.ID,
		"custom-manager-equivalent",
		false,
		false,
		legacyPermissions,
	)

	// Simulate an organization created before the version marker existed.
	require.NoError(t, db.Where("id = ?", org.ID).First(&org).Error)
	delete(org.Settings, database.ManagerSettingsPolicyVersionKey)
	require.NoError(t, db.Model(&org).Update("settings", org.Settings).Error)

	require.NoError(t, database.ApplyManagerSettingsPolicyMigration(db))
	assert.False(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceSettingsGeneral, models.ActionWrite,
	))
	assert.False(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceWebhooks, models.ActionRead,
	))
	assert.False(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourcePrivacySettings, models.ActionWrite,
	))
	assert.True(t, roleHasPermission(
		t, db, customRole.ID, models.ResourceSettingsGeneral, models.ActionWrite,
	), "custom roles must never be changed by the system-manager migration")

	require.NoError(t, db.Where("id = ?", org.ID).First(&org).Error)
	assert.NotNil(t, org.Settings[database.ManagerSettingsPolicyVersionKey])

	// A later explicit super-admin grant must survive application restarts.
	var generalWrite models.Permission
	require.NoError(t, db.Where(
		"resource = ? AND action = ?",
		models.ResourceSettingsGeneral,
		models.ActionWrite,
	).First(&generalWrite).Error)
	require.NoError(t, db.Model(&managerRole).Association("Permissions").Append(&generalWrite))
	require.NoError(t, database.ApplyManagerSettingsPolicyMigration(db))
	assert.True(t, roleHasPermission(
		t, db, managerRole.ID, models.ResourceSettingsGeneral, models.ActionWrite,
	), "the versioned migration must not reapply after an explicit later grant")
}

func TestFixSystemRolePermissionsAddsOnlyNewExpectedPermissions(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	require.NoError(t, database.SeedPermissionsAndRoles(db))
	org := models.Organization{
		BaseModel: models.BaseModel{ID: uuid.New()},
		Name:      "Role Upgrade Org",
		Settings:  models.JSONB{},
	}
	require.NoError(t, db.Create(&org).Error)
	require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))

	var agentRole models.CustomRole
	require.NoError(t, db.Where(
		"organization_id = ? AND name = ? AND is_system = ?",
		org.ID,
		"agent",
		true,
	).First(&agentRole).Error)

	var newlyIntroduced models.Permission
	require.NoError(t, db.Where(
		"resource = ? AND action = ?",
		models.ResourceConversations,
		models.ActionRead,
	).First(&newlyIntroduced).Error)
	require.NoError(t, db.Model(&agentRole).
		Association("Permissions").
		Delete(&newlyIntroduced))
	newPermissionTime := agentRole.UpdatedAt.Add(time.Minute)
	require.NoError(t, db.Model(&models.Permission{}).
		Where("id = ?", newlyIntroduced.ID).
		UpdateColumn("created_at", newPermissionTime).Error)

	require.NoError(t, database.FixSystemRolePermissions(db))
	assert.True(t, roleHasPermission(
		t,
		db,
		agentRole.ID,
		models.ResourceConversations,
		models.ActionRead,
	), "permission introduced after the role's last update should be added")

	var intentionallyRemoved models.Permission
	require.NoError(t, db.Where(
		"resource = ? AND action = ?",
		models.ResourceCRMLeads,
		models.ActionRead,
	).First(&intentionallyRemoved).Error)
	require.NoError(t, db.Model(&agentRole).
		Association("Permissions").
		Delete(&intentionallyRemoved))
	require.NoError(t, db.Model(&models.CustomRole{}).
		Where("id = ?", agentRole.ID).
		UpdateColumn("updated_at", time.Now().UTC().Add(time.Hour)).Error)

	require.NoError(t, database.FixSystemRolePermissions(db))
	assert.False(t, roleHasPermission(
		t,
		db,
		agentRole.ID,
		models.ResourceCRMLeads,
		models.ActionRead,
	), "an older permission removed after a role update must stay removed")
}

func TestSeedSystemRolesForOrgBookingDeletionDefaultsAreFreshOnly(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)
	require.NoError(t, database.SeedPermissionsAndRoles(db))
	org := testutil.CreateTestOrganization(t, db)
	require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))

	var deletion models.Permission
	require.NoError(t, db.Where("resource = ? AND action = ?",
		models.ResourceBookingSettings, models.ActionDelete).First(&deletion).Error)
	for _, name := range []string{"admin", "manager", "agent"} {
		var role models.CustomRole
		require.NoError(t, db.Where("organization_id = ? AND name = ? AND is_system = ?",
			org.ID, name, true).First(&role).Error)
		assert.Equal(t, name != "agent", roleHasPermission(t, db, role.ID,
			models.ResourceBookingSettings, models.ActionDelete), name)

		// Repeating fresh-role setup must not override a later explicit removal.
		require.NoError(t, db.Model(&role).Association("Permissions").Delete(&deletion))
	}
	require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))
	require.NoError(t, database.FixSystemRolePermissions(db))
	var roles []models.CustomRole
	require.NoError(t, db.Where("organization_id = ?", org.ID).Find(&roles).Error)
	require.Len(t, roles, 3)
	for _, role := range roles {
		assert.False(t, roleHasPermission(t, db, role.ID,
			models.ResourceBookingSettings, models.ActionDelete), role.Name)
	}
}

func TestFixSystemRolePermissionsPreservesBookingDeletionDecisions(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)
	require.NoError(t, database.SeedPermissionsAndRoles(db))
	var deletion, read models.Permission
	require.NoError(t, db.Where("resource = ? AND action = ?",
		models.ResourceBookingSettings, models.ActionDelete).First(&deletion).Error)
	require.NoError(t, db.Where("resource = ? AND action = ?",
		models.ResourceConversations, models.ActionRead).First(&read).Error)
	// Both look newly introduced. Only the ordinary read permission may upgrade.
	newPermissionTime := time.Now().UTC().Add(24 * time.Hour)
	require.NoError(t, db.Model(&models.Permission{}).Where("id IN ?", []uuid.UUID{deletion.ID, read.ID}).
		UpdateColumn("created_at", newPermissionTime).Error)

	for _, name := range []string{"admin", "manager", "agent"} {
		for _, state := range []string{"populated_missing", "empty", "explicit", "removed"} {
			t.Run(name+"/"+state, func(t *testing.T) {
				org := testutil.CreateTestOrganization(t, db)
				perms := []models.Permission{}
				if state != "empty" {
					var bookingRead models.Permission
					require.NoError(t, db.Where("resource = ? AND action = ?",
						models.ResourceBookingSettings, models.ActionRead).First(&bookingRead).Error)
					perms = append(perms, bookingRead)
				}
				if state == "explicit" || state == "removed" {
					perms = append(perms, deletion)
				}
				role := testutil.CreateTestRoleExact(t, db, org.ID, name, true, false, perms)
				if state == "removed" {
					require.NoError(t, db.Model(role).Association("Permissions").Delete(&deletion))
				}
				roleTime := time.Now().UTC().Add(-time.Hour)
				require.NoError(t, db.Model(role).UpdateColumn("updated_at", roleTime).Error)
				for attempt := 0; attempt < 2; attempt++ {
					require.NoError(t, database.FixSystemRolePermissions(db))
					assert.Equal(t, state == "explicit", roleHasPermission(t, db, role.ID,
						models.ResourceBookingSettings, models.ActionDelete))
					assert.True(t, roleHasPermission(t, db, role.ID,
						models.ResourceConversations, models.ActionRead),
						"ordinary permission upgrades and empty-role repairs must still work")
				}
			})
		}
	}
	// Custom roles are never normalized, even with a system-role name.
	for _, explicit := range []bool{false, true} {
		org := testutil.CreateTestOrganization(t, db)
		perms := []models.Permission{}
		if explicit {
			perms = append(perms, deletion)
		}
		role := testutil.CreateTestRoleExact(t, db, org.ID, "admin", false, false, perms)
		before := role.UpdatedAt
		require.NoError(t, database.FixSystemRolePermissions(db))
		var actual []models.Permission
		require.NoError(t, db.Model(role).Association("Permissions").Find(&actual))
		assert.Len(t, actual, len(perms))
		assert.Equal(t, explicit, roleHasPermission(t, db, role.ID,
			models.ResourceBookingSettings, models.ActionDelete))
		require.NoError(t, db.First(role, "id = ?", role.ID).Error)
		assert.WithinDuration(t, before, role.UpdatedAt, time.Microsecond)
	}
}

func TestSeedSystemRolesForAllOrgsDoesNotGrantBookingDeletion(t *testing.T) {
	db := testutil.SetupTestDB(t)
	for _, state := range []string{"new_timestamp", "old_timestamp", "soft_deleted_roles"} {
		t.Run(state, func(t *testing.T) {
			cleanAll(t, db)
			require.NoError(t, database.SeedPermissionsAndRoles(db))
			org := testutil.CreateTestOrganization(t, db)
			var retiredIDs []uuid.UUID
			if state == "old_timestamp" {
				require.NoError(t, db.Model(org).UpdateColumn("created_at", time.Now().UTC().Add(-72*time.Hour)).Error)
			}
			if state == "soft_deleted_roles" {
				require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))
				require.NoError(t, db.Model(&models.CustomRole{}).Where("organization_id = ?", org.ID).
					Pluck("id", &retiredIDs).Error)
				require.Len(t, retiredIDs, 3)
				require.NoError(t, db.Where("organization_id = ?", org.ID).Delete(&models.CustomRole{}).Error)
				// The existing unique-name constraint rejects recreation of
				// soft-deleted roles. Repair must not revive or bypass them.
				for attempt := 0; attempt < 2; attempt++ {
					require.Error(t, database.SeedSystemRolesForAllOrgs(db))
				}
				var retained []models.CustomRole
				require.NoError(t, db.Unscoped().Where("organization_id = ?", org.ID).Find(&retained).Error)
				require.Len(t, retained, 3)
				for _, role := range retained {
					assert.Contains(t, retiredIDs, role.ID)
					assert.True(t, role.DeletedAt.Valid)
				}
				return
			}
			for attempt := 0; attempt < 2; attempt++ {
				require.NoError(t, database.SeedSystemRolesForAllOrgs(db))
			}
			var roles []models.CustomRole
			require.NoError(t, db.Where("organization_id = ? AND is_system = ?", org.ID, true).Find(&roles).Error)
			require.Len(t, roles, 3)
			for _, role := range roles {
				assert.NotContains(t, retiredIDs, role.ID, "old roles must not be revived")
				assert.False(t, roleHasPermission(t, db, role.ID,
					models.ResourceBookingSettings, models.ActionDelete), role.Name)
				assert.True(t, roleHasPermission(t, db, role.ID,
					models.ResourceBookingSettings, models.ActionRead), role.Name)
				assert.Equal(t, role.Name != "agent", roleHasPermission(t, db, role.ID,
					models.ResourceBookingSettings, models.ActionWrite), role.Name)
			}
		})
	}
}

func TestSeedSystemRolesForAllOrgsPreservesBookingGrantsAndAssignments(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)
	require.NoError(t, database.SeedPermissionsAndRoles(db))
	org := testutil.CreateTestOrganization(t, db)
	require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))
	var admin, manager models.CustomRole
	require.NoError(t, db.Where("organization_id = ? AND name = ?", org.ID, "admin").First(&admin).Error)
	require.NoError(t, db.Where("organization_id = ? AND name = ?", org.ID, "manager").First(&manager).Error)
	require.NoError(t, db.Model(&admin).Association("Permissions").Clear())
	user := testutil.CreateTestUser(t, db, org.ID, testutil.WithRoleID(&manager.ID))
	var membership models.UserOrganization
	require.NoError(t, db.Where("user_id = ? AND organization_id = ?", user.ID, org.ID).First(&membership).Error)
	for attempt := 0; attempt < 2; attempt++ {
		require.NoError(t, database.SeedSystemRolesForAllOrgs(db))
	}
	assert.False(t, roleHasPermission(t, db, admin.ID, models.ResourceBookingSettings, models.ActionDelete))
	assert.True(t, roleHasPermission(t, db, manager.ID, models.ResourceBookingSettings, models.ActionDelete))
	require.NoError(t, db.First(user, "id = ?", user.ID).Error)
	require.NoError(t, db.First(&membership, "id = ?", membership.ID).Error)
	require.NotNil(t, user.RoleID)
	require.NotNil(t, membership.RoleID)
	assert.Equal(t, manager.ID, *user.RoleID)
	assert.Equal(t, manager.ID, *membership.RoleID)
	var roleIDs []uuid.UUID
	require.NoError(t, db.Model(&models.CustomRole{}).Where("organization_id = ?", org.ID).Pluck("id", &roleIDs).Error)
	assert.Contains(t, roleIDs, admin.ID)
	assert.Contains(t, roleIDs, manager.ID)
	assert.Len(t, roleIDs, 3)
}

func TestCreateDefaultAdminRetainedBookingDeletionPolicy(t *testing.T) {
	db := testutil.SetupTestDB(t)
	for _, state := range []string{"missing_roles", "empty_roles", "explicit_grants", "removed_grants"} {
		t.Run(state, func(t *testing.T) {
			cleanAll(t, db)
			require.NoError(t, database.SeedPermissionsAndRoles(db))
			org := testutil.CreateTestOrganization(t, db)
			var priorIDs []uuid.UUID
			if state != "missing_roles" {
				require.NoError(t, database.SeedSystemRolesForOrg(db, org.ID))
				var roles []models.CustomRole
				require.NoError(t, db.Where("organization_id = ?", org.ID).Find(&roles).Error)
				var deletion models.Permission
				require.NoError(t, db.Where("resource = ? AND action = ?",
					models.ResourceBookingSettings, models.ActionDelete).First(&deletion).Error)
				for _, role := range roles {
					priorIDs = append(priorIDs, role.ID)
					if state == "empty_roles" {
						require.NoError(t, db.Model(&role).Association("Permissions").Clear())
					} else if state == "removed_grants" {
						require.NoError(t, db.Model(&role).Association("Permissions").Delete(&deletion))
					}
				}
			}
			cfg := &config.DefaultAdminConfig{
				Email: "booking-policy@example.test", Password: "synthetic-password",
				FullName: "Synthetic booking policy administrator",
			}
			require.NoError(t, database.CreateDefaultAdmin(db, cfg))
			require.NoError(t, database.FixSystemRolePermissions(db))
			var user models.User
			require.NoError(t, db.Where("email = ?", cfg.Email).First(&user).Error)
			assert.Equal(t, org.ID, user.OrganizationID)
			require.NotNil(t, user.RoleID)
			var roles []models.CustomRole
			require.NoError(t, db.Where("organization_id = ?", org.ID).Find(&roles).Error)
			require.Len(t, roles, 3)
			for _, role := range roles {
				if len(priorIDs) != 0 {
					assert.Contains(t, priorIDs, role.ID, "retained roles must not be replaced")
				}
				assert.Equal(t, state == "explicit_grants" && role.Name != "agent",
					roleHasPermission(t, db, role.ID, models.ResourceBookingSettings, models.ActionDelete), role.Name)
				if role.Name == "admin" {
					assert.Equal(t, role.ID, *user.RoleID)
				}
			}
			var orgCount int64
			require.NoError(t, db.Model(&models.Organization{}).Count(&orgCount).Error)
			assert.Equal(t, int64(1), orgCount)
		})
	}
}

func roleHasPermission(
	t *testing.T,
	db *gorm.DB,
	roleID uuid.UUID,
	resource, action string,
) bool {
	t.Helper()
	var count int64
	require.NoError(t, db.Table("role_permissions AS rp").
		Joins("JOIN permissions AS p ON p.id = rp.permission_id").
		Where(
			"rp.custom_role_id = ? AND p.resource = ? AND p.action = ?",
			roleID,
			resource,
			action,
		).
		Count(&count).Error)
	return count > 0
}

func TestCreateIndexesEnforcesProductTenantAndLedgerIntegrity(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)
	require.NoError(t, database.CreateIndexes(db))

	orgA := testutil.CreateTestOrganization(t, db)
	orgB := testutil.CreateTestOrganization(t, db)
	contactA := testutil.CreateTestContact(t, db, orgA.ID)
	serviceA := models.BookingService{
		BaseModel:       models.BaseModel{ID: uuid.New()},
		OrganizationID:  orgA.ID,
		Name:            "Tenant A service",
		Kind:            models.BookingServiceKindAppointment,
		DurationMinutes: 30,
		DefaultCapacity: 1,
		Currency:        "MYR",
		IsActive:        true,
		Version:         1,
	}
	require.NoError(t, db.Create(&serviceA).Error)
	resourceB := models.BookingResource{
		BaseModel:      models.BaseModel{ID: uuid.New()},
		OrganizationID: orgB.ID,
		Name:           "Tenant B practitioner",
		Kind:           models.BookingResourceKindPractitioner,
		Timezone:       "Asia/Kuala_Lumpur",
		IsActive:       true,
		Version:        1,
	}
	require.NoError(t, db.Create(&resourceB).Error)

	startsAt := time.Now().UTC().Add(time.Hour)
	crossTenantEvent := models.BookingEvent{
		BaseModel:      models.BaseModel{ID: uuid.New()},
		OrganizationID: orgA.ID,
		ServiceID:      serviceA.ID,
		ResourceID:     resourceB.ID,
		StartsAt:       startsAt,
		EndsAt:         startsAt.Add(30 * time.Minute),
		Capacity:       1,
		Status:         models.BookingEventStatusScheduled,
		Version:        1,
	}
	err := db.Create(&crossTenantEvent).Error
	require.Error(t, err)
	assert.Contains(t, err.Error(), "fk_booking_events_resource_tenant")

	inconsistentInvoice := models.CommerceInvoice{
		BaseModel:      models.BaseModel{ID: uuid.New()},
		OrganizationID: orgA.ID,
		ContactID:      contactA.ID,
		InvoiceNumber:  "INV-INCONSISTENT",
		Status:         models.CommerceInvoiceStatusOpen,
		Currency:       "MYR",
		SubtotalMinor:  1000,
		TotalMinor:     1000,
		PaidMinor:      0,
		DueMinor:       500,
		Version:        1,
	}
	err = db.Create(&inconsistentInvoice).Error
	require.Error(t, err)
	assert.Contains(t, err.Error(), "chk_commerce_invoices_equation")

	channelB := models.ChannelAccount{
		BaseModel:         models.BaseModel{ID: uuid.New()},
		OrganizationID:    orgB.ID,
		Channel:           models.ChannelWebChat,
		Provider:          "native",
		Name:              "Tenant B web chat",
		ExternalAccountID: "tenant-b-widget",
		Status:            models.ChannelAccountStatusActive,
		Capabilities:      models.JSONB{},
		Config:            models.JSONB{},
		Metadata:          models.JSONB{},
	}
	require.NoError(t, db.Create(&channelB).Error)

	crossTenantConversation := models.InboxConversation{
		BaseModel:              models.BaseModel{ID: uuid.New()},
		OrganizationID:         orgA.ID,
		ChannelAccountID:       channelB.ID,
		ContactID:              contactA.ID,
		Channel:                models.ChannelWebChat,
		ExternalConversationID: "cross-tenant-thread",
		Status:                 models.InboxConversationStatusOpen,
		OpenedAt:               time.Now().UTC(),
		Config:                 models.JSONB{},
		Metadata:               models.JSONB{},
	}
	err = db.Create(&crossTenantConversation).Error
	require.Error(t, err)
	assert.Contains(t, err.Error(), "fk_inbox_conversations_account_tenant")
}

func TestCreateIndexesEnforcesOneWorkspaceOwnerForRoutableProviderIdentity(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)
	require.NoError(t, database.CreateIndexes(db))
	orgA := testutil.CreateTestOrganization(t, db)
	orgB := testutil.CreateTestOrganization(t, db)

	account := models.ChannelAccount{
		BaseModel:         models.BaseModel{ID: uuid.New()},
		OrganizationID:    orgA.ID,
		Channel:           models.ChannelInstagram,
		Provider:          "relay",
		Name:              "Tenant A Instagram",
		ExternalAccountID: "shared-instagram-identity",
		Status:            models.ChannelAccountStatusPending,
		Capabilities:      models.JSONB{},
		Config:            models.JSONB{},
		Metadata:          models.JSONB{},
	}
	require.NoError(t, db.Create(&account).Error)

	conflict := account
	conflict.ID = uuid.New()
	conflict.OrganizationID = orgB.ID
	conflict.Name = "Tenant B Instagram"
	conflict.CreatedAt = time.Time{}
	conflict.UpdatedAt = time.Time{}
	require.Error(t, db.Create(&conflict).Error)

	require.NoError(t, db.Delete(&account).Error)
	conflict.ID = uuid.New()
	conflict.CreatedAt = time.Time{}
	conflict.UpdatedAt = time.Time{}
	require.NoError(t, db.Create(&conflict).Error)
}

func TestCreateIndexesAllowsDisconnectedChannelAccountToBeReconnected(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)
	require.NoError(t, database.CreateIndexes(db))
	org := testutil.CreateTestOrganization(t, db)

	account := models.ChannelAccount{
		BaseModel:         models.BaseModel{ID: uuid.New()},
		OrganizationID:    org.ID,
		Channel:           models.ChannelInstagram,
		Provider:          "relay",
		Name:              "Clinic Instagram",
		ExternalAccountID: "clinic-instagram-identity",
		Status:            models.ChannelAccountStatusPending,
		Capabilities:      models.JSONB{},
		Config:            models.JSONB{},
		Metadata:          models.JSONB{},
	}
	require.NoError(t, db.Create(&account).Error)
	require.NoError(t, db.Delete(&account).Error)

	replacement := account
	replacement.ID = uuid.New()
	replacement.CreatedAt = time.Time{}
	replacement.UpdatedAt = time.Time{}
	replacement.DeletedAt = gorm.DeletedAt{}
	require.NoError(t, db.Create(&replacement).Error)
}

// --- CreateDefaultAdmin ---

func TestCreateDefaultAdmin_CreatesOrgAndUser(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	cfg := &config.DefaultAdminConfig{
		Email:    "test-admin@example.com",
		Password: "testpassword123",
		FullName: "Test Admin",
	}

	err := database.CreateDefaultAdmin(db, cfg)
	require.NoError(t, err)

	// Verify user was created
	var user models.User
	err = db.Where("email = ?", cfg.Email).First(&user).Error
	require.NoError(t, err)
	assert.Equal(t, cfg.FullName, user.FullName)
	assert.True(t, user.IsActive)
	assert.True(t, user.IsSuperAdmin)
	assert.NotEmpty(t, user.PasswordHash)

	// Verify an organization was created
	var org models.Organization
	err = db.First(&org).Error
	require.NoError(t, err)
	assert.Equal(t, "ReReply", org.Name)

	// Verify the user belongs to the organization
	assert.Equal(t, org.ID, user.OrganizationID)
	var roles []models.CustomRole
	require.NoError(t, db.Where("organization_id = ? AND is_system = ?", org.ID, true).Find(&roles).Error)
	require.Len(t, roles, 3)
	for _, role := range roles {
		assert.Equal(t, role.Name != "agent", roleHasPermission(t, db, role.ID,
			models.ResourceBookingSettings, models.ActionDelete), "fresh organization: "+role.Name)
	}
}

func TestCreateDefaultAdmin_Idempotent(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	cfg := &config.DefaultAdminConfig{
		Email:    "idempotent-admin@example.com",
		Password: "pass123",
		FullName: "Idempotent Admin",
	}

	require.NoError(t, database.CreateDefaultAdmin(db, cfg))
	require.NoError(t, database.CreateDefaultAdmin(db, cfg))

	var count int64
	db.Model(&models.User{}).Where("email = ?", cfg.Email).Count(&count)
	assert.Equal(t, int64(1), count, "should not create duplicate admin")
}

func TestCreateDefaultAdmin_SkipsWhenAnyUserExists(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	firstCfg := &config.DefaultAdminConfig{
		Email:    "existing-admin@example.com",
		Password: "pass123",
		FullName: "Existing Admin",
	}
	require.NoError(t, database.CreateDefaultAdmin(db, firstCfg))

	differentCfg := &config.DefaultAdminConfig{
		Email:    "new-default@example.com",
		Password: "pass456",
		FullName: "New Default",
	}
	require.NoError(t, database.CreateDefaultAdmin(db, differentCfg))

	var count int64
	require.NoError(t, db.Unscoped().Model(&models.User{}).Count(&count).Error)
	assert.Equal(t, int64(1), count, "an existing installation must not receive another default admin")
}

func TestCreateDefaultAdmin_SkipsSoftDeletedUser(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	cfg := &config.DefaultAdminConfig{
		Email:    "deleted-admin@example.com",
		Password: "pass123",
		FullName: "Deleted Admin",
	}
	require.NoError(t, database.CreateDefaultAdmin(db, cfg))

	var user models.User
	require.NoError(t, db.Where("email = ?", cfg.Email).First(&user).Error)
	require.NoError(t, db.Delete(&user).Error)
	require.NoError(t, database.CreateDefaultAdmin(db, cfg))

	var unscopedCount int64
	require.NoError(t, db.Unscoped().Model(&models.User{}).Where("email = ?", cfg.Email).Count(&unscopedCount).Error)
	assert.Equal(t, int64(1), unscopedCount, "soft-deleted users must not be recreated by migrations")

	var activeCount int64
	require.NoError(t, db.Model(&models.User{}).Where("email = ?", cfg.Email).Count(&activeCount).Error)
	assert.Zero(t, activeCount)
}

func TestCreateDefaultAdmin_UsesExistingOrg(t *testing.T) {
	db := testutil.SetupTestDB(t)
	cleanAll(t, db)

	// Pre-create an organization
	existingOrg := models.Organization{
		BaseModel: models.BaseModel{ID: uuid.New()},
		Name:      "Pre-existing Org",
		Settings:  models.JSONB{},
	}
	require.NoError(t, db.Create(&existingOrg).Error)

	cfg := &config.DefaultAdminConfig{
		Email:    "admin-existing-org@example.com",
		Password: "password",
		FullName: "Admin",
	}

	err := database.CreateDefaultAdmin(db, cfg)
	require.NoError(t, err)

	var user models.User
	err = db.Where("email = ?", cfg.Email).First(&user).Error
	require.NoError(t, err)
	assert.Equal(t, existingOrg.ID, user.OrganizationID, "admin should belong to existing org")

	// Should not have created a new org
	var orgCount int64
	db.Model(&models.Organization{}).Count(&orgCount)
	assert.Equal(t, int64(1), orgCount, "should reuse existing organization")
}
