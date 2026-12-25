#include <stddef.h>
#ifdef __APPLE__
#include <CoreFoundation/CoreFoundation.h>
#include <Security/Security.h>

static CFMutableDictionaryRef query(const char *key, size_t n) {
  CFMutableDictionaryRef q = CFDictionaryCreateMutable(NULL, 0,
      &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
  CFStringRef account = CFStringCreateWithBytes(NULL, (const UInt8 *)key, n,
                                               kCFStringEncodingASCII, false);
  if (!q || !account) {
    if (account) CFRelease(account);
    if (q) CFRelease(q);
    return NULL;
  }
  CFDictionarySetValue(q, kSecClass, kSecClassGenericPassword);
  CFDictionarySetValue(q, kSecAttrService, CFSTR("sh.botd.mac"));
  CFDictionarySetValue(q, kSecAttrAccount, account);
  CFRelease(account);
  return q;
}

int bw_load(const char *key, size_t n, unsigned char *out, size_t capacity) {
  CFMutableDictionaryRef q = query(key, n);
  if (!q) return -1;
  CFDictionarySetValue(q, kSecReturnData, kCFBooleanTrue);
  CFTypeRef value = NULL;
  OSStatus status = SecItemCopyMatching(q, &value);
  CFRelease(q);
  if (status == errSecItemNotFound) return 0;
  int result = -1;
  if (status == errSecSuccess && value && CFGetTypeID(value) == CFDataGetTypeID()) {
    CFIndex len = CFDataGetLength(value);
    if (len > 0 && (size_t)len <= capacity) {
      CFDataGetBytes(value, CFRangeMake(0, len), out);
      result = (int)len;
    }
  }
  if (value) CFRelease(value);
  return result;
}

int bw_save(const char *key, size_t n, const unsigned char *data, size_t len) {
  if (n != 101) return 0;
  CFMutableDictionaryRef q = query(key, n);
  if (!q) return 0;
  CFDataRef value = CFDataCreate(NULL, data, len);
  if (!value) {
    CFRelease(q);
    return 0;
  }
  CFDictionarySetValue(q, kSecAttrAccessible, kSecAttrAccessibleWhenUnlockedThisDeviceOnly);
  CFDictionarySetValue(q, kSecValueData, value);
  OSStatus status = SecItemAdd(q, NULL);
  CFRelease(value);
  CFRelease(q);
  return status == errSecSuccess;
}
#else
int bw_load(const char *key, size_t n, unsigned char *out, size_t capacity) {
  return -1;
}
int bw_save(const char *key, size_t n, const unsigned char *data, size_t len) {
  return 0;
}
#endif
