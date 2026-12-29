package models_test

import (
	"testing"

	"github.com/shridarpatil/whatomate/internal/models"
	"github.com/stretchr/testify/require"
)

func TestChatTranscriptExportRequiresAnExplicitRoleGrant(t *testing.T) {
	const export = "chat:export"
	var adminDefaults []string
	exportEntries := 0
	for _, permission := range models.DefaultPermissions() {
		key := permission.Resource + ":" + permission.Action
		if key == export {
			exportEntries++
			require.Equal(t, "Export chat conversations", permission.Description)
			continue
		}
		adminDefaults = append(adminDefaults, key)
	}
	require.Equal(t, 1, exportEntries)
	roles := models.SystemRolePermissions()
	require.Equal(t, adminDefaults, roles["admin"])
	for role, permissions := range roles {
		require.NotContains(t, permissions, export, role)
	}
}
