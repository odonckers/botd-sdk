// Command ask starts a session in a folder, sends it a message, and prints
// the reply as it streams.
//
//	go run ./examples/ask <folder> <message>
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/odonckers/botd-sdk/go/botd"
	"github.com/odonckers/botd-sdk/go/protocol"
)

func main() {
	folder, text := ".", "Say hello."
	if len(os.Args) > 1 {
		folder = os.Args[1]
	}
	if len(os.Args) > 2 {
		text = os.Args[2]
	}
	if err := ask(context.Background(), folder, text); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func ask(ctx context.Context, folder, text string) error {
	client, err := botd.Connect(ctx, botd.Options{Name: "ask example"})
	if err != nil {
		return err
	}
	defer client.Close()

	root, err := filepath.Abs(folder)
	if err != nil {
		return err
	}
	project := botd.NewCommandID()
	if _, err := client.Command(ctx, protocol.RequestBody{
		Method: "project_command", Project: raw(project),
		Command: raw(map[string]any{"type": "create", "root": root, "title": root}),
	}, botd.CommandOptions{}); err != nil {
		return err
	}

	info, err := client.Request(ctx, protocol.RequestBody{Method: "describe_server"})
	if err != nil {
		return err
	}
	d := info.Defaults
	thread := protocol.ThreadId(botd.NewCommandID())
	if _, err := client.Command(ctx, protocol.RequestBody{Method: "thread_command", Thread: thread, Command: raw(map[string]any{
		"type": "create", "project": project, "title": text[:min(len(text), 60)],
		"profile": d.Profile, "model": d.Model, "permission_mode": d.PermissionMode,
	})}, botd.CommandOptions{}); err != nil {
		return err
	}
	turn := protocol.TurnId(botd.NewCommandID())
	if _, err := client.Command(ctx, protocol.RequestBody{Method: "thread_command", Thread: thread, Command: raw(map[string]any{
		"type": "send_message", "turn": turn, "item": botd.NewCommandID(), "message": map[string]any{"text": text},
	})}, botd.CommandOptions{}); err != nil {
		return err
	}

	view := client.Thread(thread)
	printed := 0
	for {
		changed := view.Changed()
		if now := view.Get(); now.Value != nil {
			reply, done := replyTo(*now.Value, turn)
			fmt.Print(reply[min(printed, len(reply)):])
			printed = len(reply)
			if done {
				fmt.Println()
				return nil
			}
		}
		select {
		case <-changed:
		case <-ctx.Done():
			return ctx.Err()
		}
	}
}

// replyTo is the turn's reply so far, recorded then streaming, and whether
// the turn has settled.
func replyTo(state botd.ThreadState, turn protocol.TurnId) (string, bool) {
	var parts []string
	settled := false
	if t := state.Stream.Thread; t != nil {
		for _, i := range t.Items {
			if h := i.Content.Harness; i.Turn == turn && h != nil && h.Kind == "assistant_message" {
				parts = append(parts, h.Text)
			}
		}
		for _, x := range t.Turns {
			settled = settled || (x.ID == turn && x.State.Phase == "settled")
		}
	}
	for _, s := range state.Streaming {
		if s.Turn == turn && s.Channel == "assistant_text" {
			parts = append(parts, s.Text)
		}
	}
	return strings.Join(parts, "\n\n"), settled
}

func raw(v any) json.RawMessage {
	data, _ := json.Marshal(v)
	return data
}
