package botd

import (
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"

	"github.com/odonckers/botd-sdk/go/protocol"
)

// Protocol is the wire protocol version this package speaks.
const Protocol = 1

// MaxFrame is the largest frame, in bytes of JSON, either side may send.
const MaxFrame = 16 * 1024 * 1024

// Error is a request the server refused, or a connection that failed. Code
// is the protocol's error code, or one of this package's own:
// unreachable, not_connected, outcome_unknown, closed, unexpected,
// malformed, invalid_config.
type Error struct {
	Code    string
	Message string
	// For outcome_unknown: the command id to send the command again under.
	CommandID protocol.CommandId
}

func (e *Error) Error() string { return e.Message }

func errorf(code, format string, args ...any) *Error {
	return &Error{Code: code, Message: fmt.Sprintf(format, args...)}
}

// IsCode reports whether err is an *Error with the given code.
func IsCode(err error, code string) bool {
	e, ok := err.(*Error)
	return ok && e.Code == code
}

// readFrame reads one frame: a 4-byte big-endian length, then that many
// bytes of JSON.
func readFrame(r io.Reader) ([]byte, error) {
	var head [4]byte
	if _, err := io.ReadFull(r, head[:]); err != nil {
		return nil, err
	}
	n := binary.BigEndian.Uint32(head[:])
	if n > MaxFrame {
		return nil, errorf("malformed", "botd sent a frame of %d bytes.", n)
	}
	body := make([]byte, n)
	if _, err := io.ReadFull(r, body); err != nil {
		return nil, err
	}
	return body, nil
}

func encodeFrame(frame protocol.ClientFrame) ([]byte, error) {
	body, err := json.Marshal(frame)
	if err != nil {
		return nil, err
	}
	if len(body) > MaxFrame {
		return nil, errorf("too_large", "A frame of %d bytes is over the limit.", len(body))
	}
	out := make([]byte, 4+len(body))
	binary.BigEndian.PutUint32(out, uint32(len(body)))
	copy(out[4:], body)
	return out, nil
}
