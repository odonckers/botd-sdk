#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <openssl/err.h>
#include <openssl/hmac.h>
#include <openssl/ssl.h>
#include <poll.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static _Thread_local SSL *link_ssl;
static _Thread_local int fd = -1;
static _Thread_local int64_t current;
static _Atomic int64_t serial;
static _Thread_local unsigned char pin[32];

static int64_t now_ms(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static int ready(short events, int64_t end) {
  struct pollfd p = {fd, events, 0};
  for (;;) {
    int64_t left = end - now_ms();
    if (left <= 0) return 0;
    int n = poll(&p, 1, (int)left);
    if (n >= 0 || errno != EINTR) return n > 0;
  }
}

static int retry(int result, int64_t end) {
  int err = SSL_get_error(link_ssl, result);
  if (err == SSL_ERROR_WANT_READ) return ready(POLLIN, end);
  if (err == SSL_ERROR_WANT_WRITE) return ready(POLLOUT, end);
  return 0;
}

// Wire authenticates the complete leaf DER, including for self-signed peers.
static int verify(X509_STORE_CTX *ctx, void *arg) {
  unsigned char digest[EVP_MAX_MD_SIZE];
  unsigned int len;
  X509 *leaf = X509_STORE_CTX_get0_cert(ctx);
  int ok = leaf && X509_digest(leaf, EVP_sha256(), digest, &len) &&
           len == 32 && CRYPTO_memcmp(digest, pin, 32) == 0;
  if (!ok) {
    *(int *)arg = 1;
    X509_STORE_CTX_set_error(ctx, X509_V_ERR_CERT_REJECTED);
  }
  return ok;
}

void bw_close(int64_t id) {
  if (!id || id != current) return;
  SSL_free(link_ssl);
  link_ssl = NULL;
  close(fd);
  fd = -1;
  current = 0;
}

static int dial(const char *host, uint16_t port, int64_t end) {
  struct addrinfo hints = {.ai_socktype = SOCK_STREAM}, *list;
  char service[6];
  snprintf(service, sizeof service, "%u", port);
  if (getaddrinfo(host, service, &hints, &list)) return 0;
  for (struct addrinfo *p = list; p; p = p->ai_next) {
    fd = socket(p->ai_family, SOCK_STREAM, 0);
    if (fd < 0) continue;
    int error = 0;
    socklen_t size = sizeof error;
#ifdef SO_NOSIGPIPE
    int on = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on)) {
      close(fd);
      fd = -1;
      continue;
    }
#endif
    if (fcntl(fd, F_SETFD, FD_CLOEXEC) == 0 && fcntl(fd, F_SETFL, O_NONBLOCK) == 0 &&
        (!connect(fd, p->ai_addr, p->ai_addrlen) ||
         (errno == EINPROGRESS && ready(POLLOUT, end) &&
          !getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &size) && !error))) break;
    close(fd);
    fd = -1;
  }
  freeaddrinfo(list);
  return fd >= 0;
}

static _Thread_local int mismatch;

int64_t bw_open(const char *host, size_t n, uint16_t port, const char *hex, size_t len) {
  char name[254], fingerprint[65] = {0};
  size_t used;
  if (current || !port || !n || n >= sizeof name || memchr(host, 0, n) ||
      len != 64) return -1;
  memcpy(fingerprint, hex, len);
  if (!OPENSSL_hexstr2buf_ex(pin, sizeof pin, &used, fingerprint, 0) || used != 32) return -1;
  memcpy(name, host, n);
  name[n] = 0;
  int64_t end = now_ms() + 10000;
  if (!dial(name, port, end)) return -1;
  current = ++serial;
  mismatch = 0;
  SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
  if (ctx) {
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, NULL);
    SSL_CTX_set_cert_verify_callback(ctx, verify, &mismatch);
    if (SSL_CTX_set_min_proto_version(ctx, TLS1_3_VERSION))
      link_ssl = SSL_new(ctx);
    SSL_CTX_free(ctx);
  }
  if (link_ssl && SSL_set_fd(link_ssl, fd)) {
    int r;
    do {
      ERR_clear_error();
      r = SSL_connect(link_ssl);
      if (r == 1 && SSL_get_verify_result(link_ssl) == X509_V_OK &&
          SSL_get0_peer_certificate(link_ssl)) return current;
    } while (r != 1 && retry(r, end));
  }
  bw_close(current);
  return mismatch ? -2 : -1;
}

int bw_proof(int64_t id, const unsigned char *code, size_t n, char *out, size_t size,
             const char *expected, size_t len) {
  if (!current || id != current || n != 16 || size != 64 || (len && len != 64)) return 0;
  unsigned char msg[17 + 32], digest[32];
  memcpy(msg, len ? "botd-pair-server:" : "botd-pair-client:", 17);
  memcpy(msg + 17, pin, 32);
  unsigned int bytes;
  if (!HMAC(EVP_sha256(), code, 16, msg, sizeof msg, digest, &bytes) || bytes != 32) return 0;
  for (int i = 0; i < 32; i++) {
    out[2*i] = "0123456789abcdef"[digest[i] >> 4];
    out[2*i+1] = "0123456789abcdef"[digest[i] & 15];
  }
  return !len || CRYPTO_memcmp(out, expected, 64) == 0;
}

int64_t bw_now(void) {
  return now_ms();
}

int bw_read(int64_t id, unsigned char *out, size_t len, int64_t end) {
  if (!current || id != current || !len || len > 16777216) return -1;
  if (now_ms() >= end) return 0;
  for (;;) {
    ERR_clear_error();
    int n = SSL_read(link_ssl, out, (int)len);
    if (n > 0) return n;
    if (!retry(n, end)) return now_ms() >= end ? 0 : -1;
  }
}

int bw_write(int64_t id, const unsigned char *src, size_t len) {
  if (!current || id != current) return 0;
  int64_t end = now_ms() + 10000;
  for (size_t at = 0; at < len;) {
    size_t n;
    ERR_clear_error();
    int r = SSL_write_ex(link_ssl, src + at, len - at, &n);
    if (r == 1) at += n;
    else if (!retry(r, end)) return 0;
  }
  return 1;
}
