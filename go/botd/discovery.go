package botd

import (
	"bytes"
	"encoding/json"
	"regexp"
	"strconv"
	"strings"
)

// DiscoveryCandidate is an untrusted, expiring suggestion without a contact key.
type DiscoveryCandidate struct {
	V         int    `json:"v"`
	Endpoint  string `json:"endpoint"`
	ExpiresAt int64  `json:"expires_at"`
}

var discoveryLabel = regexp.MustCompile("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")

// ParseDiscoveryCandidate decodes one opted-in private offer offline.
// Recheck at selection using Unix milliseconds.
func ParseDiscoveryCandidate(data []byte, now int64) (DiscoveryCandidate, bool) {
	var empty, candidate DiscoveryCandidate
	if len(data) > 512 || now < 0 || !json.Valid(data) {
		return empty, false
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	if delim, err := decoder.Token(); err != nil || delim != json.Delim('{') {
		return empty, false
	}
	// Read keys individually because Unmarshal folds case and accepts duplicate keys.
	seen := make(map[string]bool)
	for decoder.More() {
		token, err := decoder.Token()
		key, ok := token.(string)
		if err != nil || !ok || seen[key] {
			return empty, false
		}
		seen[key] = true
		switch key {
		case "v":
			err = decoder.Decode(&candidate.V)
		case "endpoint":
			err = decoder.Decode(&candidate.Endpoint)
		case "expires_at":
			err = decoder.Decode(&candidate.ExpiresAt)
		default:
			return empty, false
		}
		if err != nil {
			return empty, false
		}
	}
	if candidate.V != 1 || candidate.ExpiresAt <= now || candidate.ExpiresAt-now > 120000 {
		return empty, false
	}
	host, port, ok := strings.Cut(candidate.Endpoint, ":")
	number, err := strconv.ParseUint(port, 10, 16)
	if !ok || len(host) > 253 || err != nil || number == 0 || strconv.FormatUint(number, 10) != port {
		return empty, false
	}
	labels := strings.Split(host, ".")
	for _, label := range labels {
		if !discoveryLabel.MatchString(label) {
			return empty, false
		}
	}
	if len(labels) < 2 || labels[len(labels)-1][0] < 'a' {
		return empty, false
	}
	return candidate, true
}
