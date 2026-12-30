/* Single-flight Telegram client. Only the interpreter thread calls the FFI
 * entry points. A native worker owns all TLS, DNS and streaming file I/O;
 * it never retains a MicroPython pointer or invokes the interpreter.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <poll.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <mbedtls/ctr_drbg.h>
#include <mbedtls/entropy.h>
#include <mbedtls/platform_util.h>
#include <mbedtls/net_sockets.h>
#include <mbedtls/pem.h>
#include <mbedtls/sha256.h>
#include <mbedtls/ssl.h>
#include <psa/crypto.h>

#define HOST "api.telegram.org"
#define BUNDLE "/etc/ssl/certs/ca-certificates.crt"
#define BEGIN_CERT "-----BEGIN CERTIFICATE-----"
#define END_CERT "-----END CERTIFICATE-----"

/* SHA-256 of the DER Go Daddy Root Certificate Authority - G2. It must be
 * present in the local trust store. Never trust a root supplied by a peer. */
static const unsigned char root_id[32] = {
    0x45,0x14,0x0b,0x32,0x47,0xeb,0x9c,0xc8,0xc5,0xb4,0xf0,0xd7,0xb5,0x30,0x91,0xf7,
    0x32,0x92,0x08,0x9e,0x6e,0x5a,0x63,0xe2,0x74,0x9d,0xd3,0xac,0xa9,0x19,0x8e,0xda
};
enum { NETWORK=-90001, NO_ROOT=-90002, BAD_PSA=-90003, BAD_CERT=-90004,
       FILE_ERROR=-90005, TIMEOUT=-90006, CANCELLED=-90007, RESOLVE=-90008,
       OVERSIZE=-90009, BUSY=-90010 };
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int running, cancelled, active_fd = -1, result;
static char request[4096], file[224], tail[96], response[24577];
static int expected;
static int64_t deadline;
static struct {
    mbedtls_ssl_context ssl;
    mbedtls_ssl_config conf;
    mbedtls_entropy_context entropy;
    mbedtls_ctr_drbg_context rng;
    mbedtls_x509_crt ca;
    mbedtls_net_context net;
} p;

static int find_root(void)
{
    FILE *f = fopen(BUNDLE, "r");
    if (!f) return NO_ROOT;
    char pem[4096], line[128];
    size_t used = 0;
    int rc = NO_ROOT;
    while (fgets(line, sizeof line, f)) {
        size_t n = strlen(line);
        if (!strncmp(line, BEGIN_CERT, sizeof BEGIN_CERT - 1)) used = 0;
        else if (!used) continue;
        if (n >= sizeof pem - used) { used = 0; continue; }
        memcpy(pem + used, line, n + 1);
        used += n;
        if (strncmp(line, END_CERT, sizeof END_CERT - 1)) continue;
        used = 0;
        mbedtls_pem_context ctx;
        size_t len;
        unsigned char digest[32];
        mbedtls_pem_init(&ctx);
        if (mbedtls_pem_read_buffer(&ctx, BEGIN_CERT, END_CERT,
                    (unsigned char *)pem, NULL, 0, &len) == 0) {
            const unsigned char *der = mbedtls_pem_get_buffer(&ctx, &len);
            if (!mbedtls_sha256(der, len, digest, 0) &&
                !memcmp(digest, root_id, sizeof digest)) {
                rc = mbedtls_x509_crt_parse_der(&p.ca, der, len);
                mbedtls_pem_free(&ctx);
                break;
            }
        }
        mbedtls_pem_free(&ctx);
    }
    fclose(f);
    return rc;
}

#define CHECK(call) do { int result = (call); if (result) return result; } while (0)

static int setup(int fd)
{
    p.net.fd = fd;
    mbedtls_ssl_init(&p.ssl);
    mbedtls_ssl_config_init(&p.conf);
    mbedtls_entropy_init(&p.entropy);
    mbedtls_ctr_drbg_init(&p.rng);
    mbedtls_x509_crt_init(&p.ca);
    if (psa_crypto_init() != PSA_SUCCESS) return BAD_PSA;
    CHECK(find_root());
    CHECK(mbedtls_ctr_drbg_seed(&p.rng, mbedtls_entropy_func, &p.entropy, NULL, 0));
    CHECK(mbedtls_ssl_config_defaults(&p.conf, MBEDTLS_SSL_IS_CLIENT,
                                     MBEDTLS_SSL_TRANSPORT_STREAM, MBEDTLS_SSL_PRESET_DEFAULT));
    mbedtls_ssl_conf_authmode(&p.conf, MBEDTLS_SSL_VERIFY_REQUIRED);
    mbedtls_ssl_conf_ca_chain(&p.conf, &p.ca, NULL);
    mbedtls_ssl_conf_rng(&p.conf, mbedtls_ctr_drbg_random, &p.rng);
    CHECK(mbedtls_ssl_setup(&p.ssl, &p.conf));
    CHECK(mbedtls_ssl_set_hostname(&p.ssl, HOST));
    mbedtls_ssl_set_bio(&p.ssl, &p.net, mbedtls_net_send, mbedtls_net_recv, NULL);
    return 0;
}

static int64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int wait_socket(int fd, int rc)
{
    if (rc != MBEDTLS_ERR_SSL_WANT_READ && rc != MBEDTLS_ERR_SSL_WANT_WRITE)
        return rc ? rc : NETWORK;
    struct pollfd ev = { fd, rc == MBEDTLS_ERR_SSL_WANT_READ ? POLLIN : POLLOUT, 0 };
    for (;;) {
        int left = (int)(deadline - now_ms());
        if (left <= 0) return TIMEOUT;
        int n = poll(&ev, 1, left);
        if (n < 0 && errno == EINTR) continue;
        return n > 0 ? 0 : n == 0 ? TIMEOUT : NETWORK;
    }
}

static int send_all(const char *data, size_t n)
{
    while (n) {
        if (now_ms() >= deadline) return TIMEOUT;
        int rc = mbedtls_ssl_write(&p.ssl, (const unsigned char *)data, n);
        if (rc <= 0) { CHECK(wait_socket(p.net.fd, rc)); continue; }
        data += rc;
        n -= rc;
    }
    return 0;
}

static int upload(int photo)
{
    char buf[2048];
    CHECK(send_all(request, strlen(request)));
    for (int left = expected; left > 0;) {
        ssize_t n = read(photo, buf, (size_t)left < sizeof buf ? (size_t)left : sizeof buf);
        if (n <= 0) return FILE_ERROR;
        CHECK(send_all(buf, n));
        left -= n;
    }
    return send_all(tail, strlen(tail));
}

static int exchange(int fd)
{
    int rc;
    while ((rc = mbedtls_ssl_handshake(&p.ssl)) != 0)
        CHECK(wait_socket(fd, rc));
    if (mbedtls_ssl_get_verify_result(&p.ssl)) return BAD_CERT;
    int photo = -1;
    if (expected) {
        struct stat st;
        photo = open(file, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
        if (photo < 0) return FILE_ERROR;
        if (fstat(photo, &st) || !S_ISREG(st.st_mode) || st.st_size != expected) {
            close(photo);
            return FILE_ERROR;
        }
    }
    rc = upload(photo);
    if (photo >= 0) close(photo);
    if (rc) return rc;
    size_t used = 0;
    /* Connection: close. Python also checks HTTP framing before accepting JSON. */
    while (used < sizeof response - 1) {
        if (now_ms() >= deadline) return TIMEOUT;
        rc = mbedtls_ssl_read(&p.ssl, (unsigned char *)response + used,
                              sizeof response - 1 - used);
        if (!rc || rc == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY) {
            response[used] = 0;
            return used ? 1 : NETWORK;
        }
        if (rc < 0) { CHECK(wait_socket(fd, rc)); continue; }
        used += rc;
    }
    response[used] = 0;
    return OVERSIZE;
}

static int perform(int fd, const struct addrinfo *addr)
{
    if (connect(fd, addr->ai_addr, addr->ai_addrlen)) {
        if (errno != EINPROGRESS) return NETWORK;
        CHECK(wait_socket(fd, MBEDTLS_ERR_SSL_WANT_WRITE));
        int error;
        socklen_t len = sizeof error;
        if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &len) || error) return NETWORK;
    }
    int rc = setup(fd);
    if (!rc) rc = exchange(fd);
    if (rc == 1) (void)mbedtls_ssl_close_notify(&p.ssl);
    mbedtls_ssl_free(&p.ssl);
    mbedtls_ssl_config_free(&p.conf);
    mbedtls_x509_crt_free(&p.ca);
    mbedtls_ctr_drbg_free(&p.rng);
    mbedtls_entropy_free(&p.entropy);
    /* Private, statically linked PSA instance. */
    mbedtls_psa_crypto_free();
    memset(&p, 0, sizeof p);
    return rc;
}

static void *worker(void *unused)
{
    (void)unused;
    struct addrinfo hints = { .ai_family = AF_INET, .ai_socktype = SOCK_STREAM };
    struct addrinfo *addr;
    int rc = RESOLVE;
    if (!getaddrinfo(HOST, "443", &hints, &addr)) {
        int fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
        pthread_mutex_lock(&lock);
        active_fd = fd;
        int stop = cancelled;
        pthread_mutex_unlock(&lock);
        rc = fd >= 0 && !stop ? perform(fd, addr) : NETWORK;
        freeaddrinfo(addr);
    }
    pthread_mutex_lock(&lock);
    if (active_fd >= 0) close(active_fd);
    active_fd = -1;
    mbedtls_platform_zeroize(request, sizeof request);
    result = cancelled ? CANCELLED : rc;
    running = 0;
    pthread_mutex_unlock(&lock);
    return NULL;
}

int tg_start(const char *head, const char *path, const char *end, int size, int seconds)
{
    if (strlen(head) >= sizeof request || strlen(path) >= sizeof file ||
        strlen(end) >= sizeof tail || size < 0 || size > 8192*448 ||
        seconds < 1 || seconds > 120) return OVERSIZE;
    pthread_mutex_lock(&lock);
    if (running) { pthread_mutex_unlock(&lock); return BUSY; }
    strcpy(request, head);
    strcpy(file, path);
    strcpy(tail, end);
    expected = size;
    response[0] = 0;
    deadline = now_ms() + 1000 * seconds;
    result = cancelled = 0;
    running = 1;
    pthread_t thread;
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 64 * 1024);
    int rc = pthread_create(&thread, &attr, worker, NULL);
    pthread_attr_destroy(&attr);
    if (rc) {
        running = 0;
        mbedtls_platform_zeroize(request, sizeof request);
    }
    pthread_mutex_unlock(&lock);
    return rc ? -rc : 0;
}

int tg_poll(void)
{
    pthread_mutex_lock(&lock);
    int rc = result;
    pthread_mutex_unlock(&lock);
    return rc;
}

/* Called only after tg_poll reports completion and before the next tg_start. */
const char *tg_response(void) { return response; }

void tg_cancel(void)
{
    pthread_mutex_lock(&lock);
    if (running) {
        cancelled = 1;
        if (active_fd >= 0) shutdown(active_fd, SHUT_RDWR);
    }
    pthread_mutex_unlock(&lock);
}
