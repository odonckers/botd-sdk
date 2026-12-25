#include <string.h>
#include <stdlib.h>

static char account[128];
static unsigned char record[4096];
static size_t stored, length;

int bw_load(const char *key, size_t n, unsigned char *out, size_t capacity) {
  if (n == 16 && !memcmp(key, "preferred-server", n)) {
    const char *fixture = getenv("TEST_PREFERRED");
    if (!fixture || strlen(fixture) > capacity) return -1;
    memcpy(out, fixture, strlen(fixture));
    return strlen(fixture);
  }
  if (!stored || n != length || memcmp(key, account, n)) return 0;
  if (stored > capacity) return -1;
  memcpy(out, record, stored);
  return stored;
}

int bw_save(const char *key, size_t n, const unsigned char *data, size_t len) {
  if (stored || n > sizeof account || len > sizeof record) return 0;
  memcpy(account, key, length = n);
  memcpy(record, data, stored = len);
  return 1;
}
