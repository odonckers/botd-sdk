package botd

import (
	"crypto/rand"
	"encoding/binary"
	"encoding/hex"
	"time"

	"github.com/odonckers/botd-sdk/go/protocol"
)

// NewCommandID returns a new command id: a version 7 UUID, a millisecond
// timestamp then random bits. botd keeps version 5 for the ids it
// derives, so a client mints its own as version 7.
func NewCommandID() protocol.CommandId {
	return commandIDAt(time.Now())
}

func commandIDAt(now time.Time) protocol.CommandId {
	var b [16]byte
	_, _ = rand.Read(b[:])
	var ms [8]byte
	binary.BigEndian.PutUint64(ms[:], uint64(now.UnixMilli()))
	copy(b[:6], ms[2:])
	b[6] = 0x70 | b[6]&0x0f
	b[8] = 0x80 | b[8]&0x3f
	h := hex.EncodeToString(b[:])
	return protocol.CommandId(h[:8] + "-" + h[8:12] + "-" + h[12:16] + "-" + h[16:20] + "-" + h[20:])
}
