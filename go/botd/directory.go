package botd

import (
	"context"
	"encoding/json"
	"strings"

	"github.com/odonckers/botd-sdk/go/protocol"
)

// DirectoryContact is transient. Socket and bridge connections have no TLS pin.
type DirectoryContact struct {
	Bot            protocol.BotId
	Address        string
	StandingThread protocol.ThreadId
	Role           protocol.Role
	Avatar         string
	session        <-chan struct{}
}

// ContactDirectory returns the public list for nil, or resolves exactly one address.
// An older daemon returns an unknown_method error. A successful empty list has no error.
func (c *Client) ContactDirectory(ctx context.Context, address *string) ([]DirectoryContact, error) {
	return c.directory(ctx, address, nil)
}

func (c *Client) directory(ctx context.Context, address *string, session <-chan struct{}) ([]DirectoryContact, error) {
	c.mu.Lock()
	live := c.live
	c.mu.Unlock()
	if live == nil {
		return nil, errorf("not_connected", "No active daemon.")
	}
	if session != nil && session != live.done {
		return nil, errorf("unavailable", "Connection changed.")
	}
	server, role := live.hello.Server, live.hello.Role
	if role != protocol.RoleOperator && role != protocol.RoleObserver {
		return nil, errorf("forbidden", "This role cannot read contacts.")
	}
	invalid := errorf("malformed", "Invalid directory response.")
	if !contactBot.MatchString(server) {
		return nil, invalid
	}
	request := map[string]string{"method": "list_contacts"}
	if address != nil {
		name, host, ok := strings.Cut(*address, "@")
		if !ok || !contactBot.MatchString(name) || !contactBot.MatchString(host) {
			return nil, errorf("malformed", "Expected bot@server.")
		}
		if host != server {
			return []DirectoryContact{}, nil
		}
		request = map[string]string{"method": "resolve_contact", "address": *address}
	}
	response, err := c.exchange(ctx, request, live.done)
	if err != nil {
		return nil, err
	}
	var answer struct {
		Entries []struct {
			ID       protocol.BotId
			Name     string
			Standing *protocol.ThreadId `json:"standing_thread"`
			Avatar   string
		}
	}
	if response.body.Kind != "contacts" || json.Unmarshal(response.raw, &answer) != nil || answer.Entries == nil || address != nil && len(answer.Entries) > 1 {
		return nil, invalid
	}
	rows := make([]DirectoryContact, 0, len(answer.Entries))
	ids, names := map[protocol.BotId]bool{}, map[string]bool{}
	for _, e := range answer.Entries {
		display := e.Name + "@" + server
		if !contactID.MatchString(string(e.ID)) || !contactBot.MatchString(e.Name) || e.Name == "person" || e.Name == "botd" || ids[e.ID] || names[e.Name] || address != nil && display != *address {
			return nil, invalid
		}
		ids[e.ID], names[e.Name] = true, true
		row := DirectoryContact{Bot: e.ID, Address: display, Role: role, session: live.done}
		if e.Standing != nil {
			if !contactID.MatchString(string(*e.Standing)) {
				return nil, invalid
			}
			row.StandingThread = *e.Standing
		}
		switch e.Avatar {
		case "orbit", "blink", "bounce":
			row.Avatar = e.Avatar
		}
		rows = append(rows, row)
	}
	select {
	case <-live.done:
		return nil, errorf("unavailable", "Connection changed.")
	default:
		return rows, nil
	}
}

// ContactThread rechecks an operator's selection immediately before sending.
func (c *Client) ContactThread(ctx context.Context, row DirectoryContact) (protocol.ThreadId, error) {
	if row.Role != protocol.RoleOperator {
		return "", errorf("forbidden", "An observer cannot send.")
	}
	return c.currentContact(ctx, row)
}

func (c *Client) currentContact(ctx context.Context, row DirectoryContact) (protocol.ThreadId, error) {
	unavailable := errorf("unavailable", "Refresh the contact before continuing.")
	if row.session == nil || row.StandingThread == "" {
		return "", unavailable
	}
	rows, err := c.directory(ctx, &row.Address, row.session)
	if err != nil {
		return "", err
	}
	if len(rows) != 1 || rows[0].Bot != row.Bot || rows[0].StandingThread != row.StandingThread || rows[0].Role != row.Role {
		return "", unavailable
	}
	return row.StandingThread, nil
}

// SubscribeContact rechecks the selection on this connection before subscribing.
func (c *Client) SubscribeContact(ctx context.Context, row DirectoryContact) (*View[ThreadState], error) {
	target, err := c.currentContact(ctx, row)
	if err != nil {
		return nil, err
	}
	view := subscribeOn(c, threadMirror(target), row.session)
	if view == nil {
		return nil, errorf("unavailable", "Connection changed.")
	}
	return view, nil
}
