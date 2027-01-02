package handlers_test

import (
	"encoding/json"
	"testing"

	"github.com/google/uuid"
	"github.com/shridarpatil/whatomate/internal/handlers"
	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/shridarpatil/whatomate/test/testutil"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"github.com/valyala/fasthttp"
	"github.com/zerodha/fastglue"
)

func createRoleOperator(
	t *testing.T,
	app *handlers.App,
	orgID uuid.UUID,
	permissionKeys ...string,
) *models.User {
	t.Helper()
	role := testutil.CreateTestRoleWithKeys(t, app.DB, orgID, "role-operator", permissionKeys)
	return testutil.CreateTestUser(t, app.DB, orgID, testutil.WithRoleID(&role.ID))
}

func TestApp_ListRoles_Success(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	permissions := testutil.GetOrCreateTestPermissions(t, app.DB)

	// Create some roles
	adminRole := testutil.CreateTestRoleExact(t, app.DB, org.ID, "Admin", true, false, permissions)
	agentRole := testutil.CreateTestRoleExact(t, app.DB, org.ID, "Agent", false, true, permissions[:3])

	// Create a user to make the request
	user := testutil.CreateTestUser(t, app.DB, org.ID, testutil.WithEmail(testutil.UniqueEmail("list-roles")), testutil.WithRoleID(&adminRole.ID))

	req := testutil.NewGETRequest(t)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)

	err := app.ListRoles(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))

	var resp struct {
		Status string `json:"status"`
		Data   struct {
			Roles []handlers.RoleResponse `json:"roles"`
		} `json:"data"`
	}
	err = json.Unmarshal(testutil.GetResponseBody(req), &resp)
	require.NoError(t, err)

	assert.Equal(t, "success", resp.Status)
	assert.Len(t, resp.Data.Roles, 2)

	// Check that roles are sorted (system first, then by name)
	assert.Equal(t, adminRole.Name, resp.Data.Roles[0].Name)
	assert.True(t, resp.Data.Roles[0].IsSystem)
	assert.Equal(t, agentRole.Name, resp.Data.Roles[1].Name)
	assert.True(t, resp.Data.Roles[1].IsDefault)
}

func TestApp_GetRole_Success(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	permissions := testutil.GetOrCreateTestPermissions(t, app.DB)

	role := testutil.CreateTestRoleExact(t, app.DB, org.ID, "Test Role", false, false, permissions[:2])
	user := createRoleOperator(t, app, org.ID, "roles:read")

	req := testutil.NewGETRequest(t)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)
	req.RequestCtx.SetUserValue("id", role.ID.String())

	err := app.GetRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))

	var resp struct {
		Status string                `json:"status"`
		Data   handlers.RoleResponse `json:"data"`
	}
	err = json.Unmarshal(testutil.GetResponseBody(req), &resp)
	require.NoError(t, err)

	assert.Equal(t, "success", resp.Status)
	assert.Equal(t, role.ID, resp.Data.ID)
	assert.Equal(t, role.Name, resp.Data.Name)
	assert.Len(t, resp.Data.Permissions, 2)
}

func TestApp_GetRole_NotFound(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	user := createRoleOperator(t, app, org.ID, "roles:read")

	req := testutil.NewGETRequest(t)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)
	req.RequestCtx.SetUserValue("id", uuid.New().String())

	err := app.GetRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusNotFound, testutil.GetResponseStatusCode(req))
}

func TestApp_CreateRole_Success(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	permissions := testutil.GetOrCreateTestPermissions(t, app.DB)
	user := createRoleOperator(t, app, org.ID, "roles:write")

	reqBody := handlers.RoleRequest{
		Name:        "New Role",
		Description: "A new custom role",
		IsDefault:   false,
		Permissions: []string{"users:read", "users:write"},
	}

	req := testutil.NewJSONRequest(t, reqBody)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)

	err := app.CreateRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))

	var resp struct {
		Status string                `json:"status"`
		Data   handlers.RoleResponse `json:"data"`
	}
	err = json.Unmarshal(testutil.GetResponseBody(req), &resp)
	require.NoError(t, err)

	assert.Equal(t, "success", resp.Status)
	assert.Equal(t, "New Role", resp.Data.Name)
	assert.Equal(t, "A new custom role", resp.Data.Description)
	assert.False(t, resp.Data.IsSystem)
	assert.Len(t, resp.Data.Permissions, 2)

	// Verify permissions were assigned correctly
	var dbRole models.CustomRole
	require.NoError(t, app.DB.Preload("Permissions").First(&dbRole, "id = ?", resp.Data.ID).Error)
	assert.Len(t, dbRole.Permissions, 2)

	// Clean up permissions for next test
	_ = permissions
}

func TestApp_CreateRole_DuplicateName(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	_ = testutil.GetOrCreateTestPermissions(t, app.DB)

	testutil.CreateTestRoleExact(t, app.DB, org.ID, "Existing Role", false, false, nil)
	user := createRoleOperator(t, app, org.ID, "roles:write")

	reqBody := handlers.RoleRequest{
		Name:        "Existing Role",
		Description: "Trying to create duplicate",
		Permissions: []string{},
	}

	req := testutil.NewJSONRequest(t, reqBody)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)

	err := app.CreateRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusConflict, testutil.GetResponseStatusCode(req))
}

func TestApp_CreateRole_MissingName(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	user := createRoleOperator(t, app, org.ID, "roles:write")

	reqBody := handlers.RoleRequest{
		Name:        "",
		Description: "Role without name",
		Permissions: []string{},
	}

	req := testutil.NewJSONRequest(t, reqBody)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)

	err := app.CreateRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusBadRequest, testutil.GetResponseStatusCode(req))
}

func TestApp_CreateRole_WithDefaultFlag(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	_ = testutil.GetOrCreateTestPermissions(t, app.DB)

	// Create an existing default role
	existingDefault := testutil.CreateTestRoleExact(t, app.DB, org.ID, "Old Default", false, true, nil)
	user := createRoleOperator(t, app, org.ID, "roles:write")

	reqBody := handlers.RoleRequest{
		Name:        "New Default Role",
		Description: "This will be the new default",
		IsDefault:   true,
		Permissions: []string{},
	}

	req := testutil.NewJSONRequest(t, reqBody)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)

	err := app.CreateRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))

	// Verify the old default was unset
	var oldDefault models.CustomRole
	require.NoError(t, app.DB.First(&oldDefault, "id = ?", existingDefault.ID).Error)
	assert.False(t, oldDefault.IsDefault)
}

func TestApp_UpdateRole_Success(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	permissions := testutil.GetOrCreateTestPermissions(t, app.DB)

	role := testutil.CreateTestRoleExact(t, app.DB, org.ID, "Editable Role", false, false, permissions[:1])
	user := createRoleOperator(t, app, org.ID, "roles:write")

	reqBody := handlers.RoleRequest{
		Name:        "Updated Role Name",
		Description: "Updated description",
		Permissions: []string{"users:read", "users:write", "contacts:read"},
	}

	req := testutil.NewJSONRequest(t, reqBody)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)
	req.RequestCtx.SetUserValue("id", role.ID.String())

	err := app.UpdateRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))

	var resp struct {
		Status string                `json:"status"`
		Data   handlers.RoleResponse `json:"data"`
	}
	err = json.Unmarshal(testutil.GetResponseBody(req), &resp)
	require.NoError(t, err)

	assert.Equal(t, "Updated Role Name", resp.Data.Name)
	assert.Equal(t, "Updated description", resp.Data.Description)
	assert.Len(t, resp.Data.Permissions, 3)
}

func TestApp_UpdateRole_ExplicitEmptyPermissions(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	permissions := testutil.GetOrCreateTestPermissions(t, app.DB)
	require.GreaterOrEqual(t, len(permissions), 2)
	operator := createRoleOperator(t, app, org.ID, "roles:write")
	custom := testutil.CreateTestRoleExact(t, app.DB, org.ID, "Clearable", false, true, permissions[:2])
	system := testutil.CreateTestRoleExact(t, app.DB, org.ID, "manager", true, false, permissions[:2])
	keys := []string{permissions[0].Resource + ":" + permissions[0].Action, permissions[1].Resource + ":" + permissions[1].Action}

	check := func(role *models.CustomRole, super bool, data map[string]any, want []string) {
		t.Helper()
		req := testutil.NewJSONRequest(t, data)
		testutil.SetAuthContext(req, org.ID, operator.ID)
		req.RequestCtx.SetUserValue("id", role.ID.String())
		req.RequestCtx.SetUserValue("is_super_admin", super)
		require.NoError(t, app.UpdateRole(req))
		require.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))

		var result struct {
			Data handlers.RoleResponse `json:"data"`
		}
		require.NoError(t, json.Unmarshal(testutil.GetResponseBody(req), &result))
		require.Equal(t, role.IsDefault, result.Data.IsDefault)
		require.NotNil(t, result.Data.Permissions)
		require.ElementsMatch(t, want, result.Data.Permissions)

		var saved models.CustomRole
		require.NoError(t, app.DB.Preload("Permissions").First(&saved, "id = ?", role.ID).Error)
		var actual []string
		for _, p := range saved.Permissions {
			actual = append(actual, p.Resource+":"+p.Action)
		}
		require.ElementsMatch(t, want, actual)
	}

	require.Contains(t, models.SystemRolePermissions(), system.Name)
	reject := func(role *models.CustomRole, selection []string) {
		t.Helper()
		req := testutil.NewJSONRequest(t, map[string]any{"permissions": selection, "description": "Must not save"})
		testutil.SetAuthContext(req, org.ID, operator.ID)
		req.RequestCtx.SetUserValue("id", role.ID.String())
		req.RequestCtx.SetUserValue("is_super_admin", true)
		require.NoError(t, app.UpdateRole(req))
		require.Equal(t, fasthttp.StatusBadRequest, testutil.GetResponseStatusCode(req))

		var saved models.CustomRole
		require.NoError(t, app.DB.Preload("Permissions").First(&saved, "id = ?", role.ID).Error)
		require.NotEqual(t, "Must not save", saved.Description)
		var actual []string
		for _, p := range saved.Permissions {
			actual = append(actual, p.Resource+":"+p.Action)
		}
		require.ElementsMatch(t, keys, actual)
		require.Equal(t, role.IsDefault, saved.IsDefault)
	}

	for _, role := range []*models.CustomRole{custom, system} {
		reject(role, []string{"bad-key"})
		reject(role, []string{"missing_fixture:unknown"})
		reject(role, []string{keys[0], "missing_fixture:unknown"})
		reject(role, []string{keys[0], keys[0]})
	}
	reject(system, []string{})

	check(custom, false, map[string]any{"description": "Metadata only"}, keys)
	check(custom, false, map[string]any{"permissions": nil}, keys)
	clear := map[string]any{"permissions": []string{}}
	check(custom, false, clear, []string{})
	check(custom, false, clear, []string{})
	check(system, false, clear, keys)
	check(system, true, map[string]any{"permissions": keys[:1]}, keys[:1])
}

func TestApp_UpdateRole_SystemRoleOnlyDescription(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	permissions := testutil.GetOrCreateTestPermissions(t, app.DB)

	// Create a system role
	systemRole := testutil.CreateTestRoleExact(t, app.DB, org.ID, "System Admin", true, false, permissions)
	user := createRoleOperator(t, app, org.ID, "roles:write")

	reqBody := handlers.RoleRequest{
		Name:        "Changed Name",         // Should be ignored for system roles
		Description: "Updated description",  // Only this should be updated
		Permissions: []string{"users:read"}, // Should be ignored for system roles
	}

	req := testutil.NewJSONRequest(t, reqBody)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)
	req.RequestCtx.SetUserValue("id", systemRole.ID.String())

	err := app.UpdateRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))

	var resp struct {
		Status string                `json:"status"`
		Data   handlers.RoleResponse `json:"data"`
	}
	err = json.Unmarshal(testutil.GetResponseBody(req), &resp)
	require.NoError(t, err)

	// Name should not change for system roles
	assert.Equal(t, "System Admin", resp.Data.Name)
	assert.Equal(t, "Updated description", resp.Data.Description)
	// Permissions should remain the same
	assert.Len(t, resp.Data.Permissions, len(permissions))
}

func TestApp_UpdateRole_NotFound(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	user := createRoleOperator(t, app, org.ID, "roles:write")

	reqBody := handlers.RoleRequest{
		Name: "Updated Name",
	}

	req := testutil.NewJSONRequest(t, reqBody)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)
	req.RequestCtx.SetUserValue("id", uuid.New().String())

	err := app.UpdateRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusNotFound, testutil.GetResponseStatusCode(req))
}

func TestApp_DeleteRole_Success(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)

	role := testutil.CreateTestRoleExact(t, app.DB, org.ID, "Deletable Role", false, false, nil)
	user := createRoleOperator(t, app, org.ID, "roles:delete")

	req := testutil.NewGETRequest(t)
	req.RequestCtx.Request.Header.SetMethod("DELETE")
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)
	req.RequestCtx.SetUserValue("id", role.ID.String())

	err := app.DeleteRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))

	// Verify role was deleted
	var dbRole models.CustomRole
	err = app.DB.First(&dbRole, "id = ?", role.ID).Error
	assert.Error(t, err) // Should be not found
}

func TestApp_DeleteRole_SystemRole(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)

	systemRole := testutil.CreateTestRoleExact(t, app.DB, org.ID, "System Role", true, false, nil)
	user := createRoleOperator(t, app, org.ID, "roles:delete")

	req := testutil.NewGETRequest(t)
	req.RequestCtx.Request.Header.SetMethod("DELETE")
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)
	req.RequestCtx.SetUserValue("id", systemRole.ID.String())

	err := app.DeleteRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusBadRequest, testutil.GetResponseStatusCode(req))

	// Verify role still exists
	var dbRole models.CustomRole
	require.NoError(t, app.DB.First(&dbRole, "id = ?", systemRole.ID).Error)
}

func TestApp_DeleteRole_WithAssignedUsers(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)

	role := testutil.CreateTestRoleExact(t, app.DB, org.ID, "Role With Users", false, false, nil)
	// Create a user with this role
	testutil.CreateTestUser(t, app.DB, org.ID, testutil.WithEmail(testutil.UniqueEmail("assigned-user")), testutil.WithRoleID(&role.ID))
	adminUser := createRoleOperator(t, app, org.ID, "roles:delete")

	req := testutil.NewGETRequest(t)
	req.RequestCtx.Request.Header.SetMethod("DELETE")
	req.RequestCtx.SetUserValue("user_id", adminUser.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)
	req.RequestCtx.SetUserValue("id", role.ID.String())

	err := app.DeleteRole(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusBadRequest, testutil.GetResponseStatusCode(req))
}

func TestApp_ListPermissions_Success(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	permissions := testutil.GetOrCreateTestPermissions(t, app.DB)
	user := createRoleOperator(t, app, org.ID, "roles:read")

	req := testutil.NewGETRequest(t)
	req.RequestCtx.SetUserValue("user_id", user.ID)
	req.RequestCtx.SetUserValue("organization_id", org.ID)

	err := app.ListPermissions(req)
	require.NoError(t, err)
	assert.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))

	var resp struct {
		Status string `json:"status"`
		Data   struct {
			Permissions []handlers.PermissionResponse `json:"permissions"`
		} `json:"data"`
	}
	err = json.Unmarshal(testutil.GetResponseBody(req), &resp)
	require.NoError(t, err)

	assert.Equal(t, "success", resp.Status)
	assert.GreaterOrEqual(t, len(resp.Data.Permissions), len(permissions))

	// Verify permission format
	for _, perm := range resp.Data.Permissions {
		assert.NotEmpty(t, perm.Resource)
		assert.NotEmpty(t, perm.Action)
		assert.Equal(t, perm.Resource+":"+perm.Action, perm.Key)
	}
}

func TestApp_RoleReadEndpoints_RequireReadPermission(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	role := testutil.CreateTestRoleWithKeys(t, app.DB, org.ID, "target-role", []string{"contacts:read"})
	user := testutil.CreateTestUser(t, app.DB, org.ID, testutil.WithRoleID(&role.ID))

	tests := []struct {
		name string
		call func(*handlers.App, *fastglue.Request) error
		path bool
	}{
		{name: "list roles", call: (*handlers.App).ListRoles},
		{name: "get role", call: (*handlers.App).GetRole, path: true},
		{name: "list permissions", call: (*handlers.App).ListPermissions},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			req := testutil.NewGETRequest(t)
			testutil.SetAuthContext(req, org.ID, user.ID)
			if tt.path {
				req.RequestCtx.SetUserValue("id", role.ID.String())
			}

			require.NoError(t, tt.call(app, req))
			assert.Equal(t, fasthttp.StatusForbidden, testutil.GetResponseStatusCode(req))
		})
	}
}

func TestApp_CreateRole_RequiresWritePermission(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	user := createRoleOperator(t, app, org.ID, "roles:read")

	req := testutil.NewJSONRequest(t, handlers.RoleRequest{
		Name:        "Unauthorized Role",
		Permissions: []string{"users:write"},
	})
	testutil.SetAuthContext(req, org.ID, user.ID)

	require.NoError(t, app.CreateRole(req))
	assert.Equal(t, fasthttp.StatusForbidden, testutil.GetResponseStatusCode(req))

	var count int64
	require.NoError(t, app.DB.Model(&models.CustomRole{}).
		Where("organization_id = ? AND name = ?", org.ID, "Unauthorized Role").
		Count(&count).Error)
	assert.Zero(t, count)
}

func TestApp_UpdateRole_PreventsCustomRoleSelfEscalation(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	role := testutil.CreateTestRoleWithKeys(t, app.DB, org.ID, "reviewer", []string{"roles:read"})
	user := testutil.CreateTestUser(t, app.DB, org.ID, testutil.WithRoleID(&role.ID))

	req := testutil.NewJSONRequest(t, handlers.RoleRequest{
		Name:        "Escalated Reviewer",
		Permissions: []string{"roles:read", "roles:write", "users:write"},
	})
	testutil.SetAuthContext(req, org.ID, user.ID)
	req.RequestCtx.SetUserValue("id", role.ID.String())

	require.NoError(t, app.UpdateRole(req))
	assert.Equal(t, fasthttp.StatusForbidden, testutil.GetResponseStatusCode(req))

	var persisted models.CustomRole
	require.NoError(t, app.DB.Preload("Permissions").First(&persisted, "id = ?", role.ID).Error)
	assert.Equal(t, role.Name, persisted.Name)
	require.Len(t, persisted.Permissions, 1)
	assert.Equal(t, "roles:read", persisted.Permissions[0].Resource+":"+persisted.Permissions[0].Action)
}

func TestApp_DeleteRole_RequiresDeletePermission(t *testing.T) {
	app := newTestApp(t)
	org := testutil.CreateTestOrganization(t, app.DB)
	target := testutil.CreateTestRoleExact(t, app.DB, org.ID, "Protected Role", false, false, nil)
	user := createRoleOperator(t, app, org.ID, "roles:read")

	req := testutil.NewGETRequest(t)
	req.RequestCtx.Request.Header.SetMethod("DELETE")
	testutil.SetAuthContext(req, org.ID, user.ID)
	req.RequestCtx.SetUserValue("id", target.ID.String())

	require.NoError(t, app.DeleteRole(req))
	assert.Equal(t, fasthttp.StatusForbidden, testutil.GetResponseStatusCode(req))

	var persisted models.CustomRole
	require.NoError(t, app.DB.First(&persisted, "id = ?", target.ID).Error)
}

// The selected role belongs to one workspace. Its only member has a
// different home role. This is the assignment shape used for Chat Export.
func TestApp_RoleUsersIncludeWorkspaceMembership(t *testing.T) {
	db, _ := testutil.OpenIsolatedTestDatabaseAsAdmin(t)
	app := &handlers.App{DB: db, Log: testutil.NopLogger()}
	org := testutil.CreateTestOrganization(t, db)
	home := testutil.CreateTestOrganization(t, db)
	editor := createRoleOperator(t, app, org.ID, "roles:read", "roles:write", "roles:delete")
	role := testutil.CreateTestRoleWithKeys(t, db, org.ID, "export-review", []string{"chat:read"})
	targetID := role.ID
	other := testutil.CreateTestRoleWithKeys(t, db, home.ID, "other", []string{"chat:read"})
	staff := testutil.CreateTestUser(t, db, home.ID, testutil.WithRoleID(&other.ID))
	membership := models.UserOrganization{BaseModel: models.BaseModel{ID: uuid.New()}, UserID: staff.ID,
		OrganizationID: org.ID, RoleID: &targetID, Source: models.MembershipSourceDirect}
	bind := func(req *fastglue.Request) {
		t.Helper()
		testutil.SetAuthContext(req, org.ID, editor.ID)
		testutil.SetHeader(req, "X-Organization-ID", org.ID.String())
		req.RequestCtx.SetUserValue("id", targetID.String())
	}
	check := func(want int64) {
		t.Helper()
		require.Equal(t, role.ID, targetID)
		list := testutil.NewGETRequest(t)
		bind(list)
		require.NoError(t, app.ListRoles(list))
		require.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(list))
		var result struct {
			Roles []handlers.RoleResponse `json:"roles"`
		}
		testutil.ParseEnvelopeResponse(t, list, &result)
		found := false
		for _, row := range result.Roles {
			if row.ID == targetID {
				require.Equal(t, want, row.UserCount)
				found = true
			}
		}
		require.True(t, found)
		req := testutil.NewGETRequest(t)
		bind(req)
		require.NoError(t, app.GetRole(req))
		require.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))
		var got handlers.RoleResponse
		testutil.ParseEnvelopeResponse(t, req, &got)
		require.Equal(t, want, got.UserCount)
	}
	remove := func(status int) {
		t.Helper()
		req := testutil.NewGETRequest(t)
		req.RequestCtx.Request.Header.SetMethod("DELETE")
		bind(req)
		require.NoError(t, app.DeleteRole(req))
		require.Equal(t, status, testutil.GetResponseStatusCode(req))
	}
	check(0)
	require.NoError(t, db.Create(&membership).Error)
	var assigned int64
	require.NoError(t, db.Model(&models.UserOrganization{}).
		Where("organization_id = ? AND user_id = ? AND role_id = ?", org.ID, staff.ID, targetID).
		Count(&assigned).Error)
	require.EqualValues(t, 1, assigned)
	require.True(t, app.HasPermission(staff.ID, models.ResourceChat, models.ActionRead, org.ID))
	check(1)
	// A reference from another workspace must not affect the displayed count.
	outsideRole := targetID
	outside := testutil.CreateTestUser(t, db, home.ID, testutil.WithRoleID(&outsideRole))
	check(1)
	require.NoError(t, db.Model(&models.User{}).Where("id = ?", outside.ID).Update("role_id", other.ID).Error)
	require.NoError(t, db.Model(&models.UserOrganization{}).
		Where("organization_id = ? AND user_id = ?", home.ID, outside.ID).Update("role_id", other.ID).Error)
	check(1)
	req := testutil.NewJSONRequest(t, map[string]any{"description": "synthetic description"})
	bind(req)
	require.NoError(t, app.UpdateRole(req))
	require.Equal(t, fasthttp.StatusOK, testutil.GetResponseStatusCode(req))
	var edited handlers.RoleResponse
	testutil.ParseEnvelopeResponse(t, req, &edited)
	require.EqualValues(t, 1, edited.UserCount)
	require.ElementsMatch(t, []string{"chat:read"}, edited.Permissions)
	remove(fasthttp.StatusBadRequest)
	check(1)
	// A home assignee has two references to this role but must count once.
	primaryRole := targetID
	primary := testutil.CreateTestUser(t, db, org.ID, testutil.WithRoleID(&primaryRole))
	check(2)
	require.NoError(t, db.Model(staff).Update("is_active", false).Error)
	check(2)
	require.NoError(t, db.Delete(&membership).Error)
	check(1)
	require.NoError(t, db.Model(&models.UserOrganization{}).Where("organization_id = ? AND user_id = ?", org.ID, primary.ID).Update("role_id", nil).Error)
	check(1)
	remove(fasthttp.StatusBadRequest)
	require.NoError(t, db.Model(&models.User{}).Where("id = ?", primary.ID).Update("role_id", nil).Error)
	check(0)
	remove(fasthttp.StatusOK)
	t.Log("role observation assigned=1 list=1 detail=1 foreign=0")
}
