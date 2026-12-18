// Command sessions prints botd's sessions, then the list again each time
// one changes.
//
//	go run ./examples/sessions [host]
package main

import (
	"context"
	"fmt"
	"os"

	"github.com/odonckers/botd-sdk/go/botd"
	"github.com/odonckers/botd-sdk/go/protocol"
)

func main() {
	var host string
	if len(os.Args) > 1 {
		host = os.Args[1]
	}
	client, err := botd.Connect(context.Background(), botd.Options{Host: host, Name: "sessions example"})
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	defer client.Close()
	hello := client.Hello()
	fmt.Printf("connected to %s as %s\n", hello.Server, hello.Role)

	shell := client.Shell()
	for {
		changed := shell.Changed()
		if now := shell.Get(); now.Sync == botd.Live && now.Value != nil {
			printShell(*now.Value)
		}
		<-changed
	}
}

func printShell(shell protocol.ShellSnapshot) {
	for _, t := range shell.Threads {
		fmt.Printf("%-8s %s\n", t.Status, t.Title)
	}
	fmt.Println("--")
}
