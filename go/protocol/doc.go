// Package protocol holds the types of botd's wire protocol, generated from
// the schema in the repository's protocol/ folder.
package protocol

//go:generate go run ../internal/protocolgen -schema ../../protocol -out types.go
