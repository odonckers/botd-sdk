package botd

import (
	"regexp"

	"github.com/odonckers/botd-sdk/go/protocol"
)

// ContactKey is a portable reference. Use only a certificate pin verified on this connection.
type ContactKey struct {
	Fingerprint string         `json:"fingerprint"`
	Bot         protocol.BotId `json:"bot"`
}

// Contact describes one shell reading. Inventory only. The hello role grants no per-bot permission.
type Contact struct {
	Key             *ContactKey
	Bot             protocol.BotId
	Address         string
	Sync            Sync
	StandingThread  protocol.ThreadId
	Role            protocol.Role
	DirectoryPolicy string
}

var contactID = regexp.MustCompile("^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
var contactBot = regexp.MustCompile("^[a-z0-9-]{1,64}$")
var contactPin = regexp.MustCompile("^[0-9a-f]{64}$")

// ListContacts requires the TLS fingerprint verified by the paired connection on every route.
func ListContacts(fingerprint, server string, shell *protocol.ShellSnapshot, sync Sync, role protocol.Role) []Contact {
	if !contactPin.MatchString(fingerprint) {
		return nil
	}
	rows := SessionContacts(server, shell, sync, role)
	for i := range rows {
		rows[i].Key = &ContactKey{fingerprint, rows[i].Bot}
	}
	return rows
}

// SessionContacts provides transient inventory for one authorized session without durable keys.
func SessionContacts(server string, shell *protocol.ShellSnapshot, sync Sync, role protocol.Role) []Contact {
	if shell == nil || sync != Live || role != protocol.RoleOperator && role != protocol.RoleObserver || !contactBot.MatchString(server) {
		return nil
	}
	ids, names := make(map[protocol.BotId]bool), make(map[string]bool)
	var rows []Contact
	owners := make(map[protocol.ThreadId]protocol.BotId)
	for _, thread := range shell.Threads {
		if !thread.Archived && thread.Parent == "" && thread.Task == "" {
			owners[thread.ID] = thread.Bot
		}
	}
	for _, bot := range shell.Bots {
		if ids[bot.ID] || names[bot.Name] || !contactID.MatchString(string(bot.ID)) || !contactBot.MatchString(bot.Name) || bot.Name == "person" || bot.Name == "botd" {
			return nil
		}
		ids[bot.ID], names[bot.Name] = true, true
		row := Contact{Bot: bot.ID, Address: bot.Name + "@" + server, Sync: sync, Role: role, DirectoryPolicy: "unknown"}
		if owners[bot.StandingThread] == bot.ID && contactID.MatchString(string(bot.StandingThread)) {
			row.StandingThread = bot.StandingThread

		}
		rows = append(rows, row)
	}
	return rows
}

// ResolveContact looks up a saved reference in the current live inventory.
func ResolveContact(saved ContactKey, rows []Contact) (Contact, bool) {
	for _, row := range rows {
		if row.Sync == Live && row.Key != nil && *row.Key == saved {
			return row, true
		}
	}
	return Contact{}, false
}
