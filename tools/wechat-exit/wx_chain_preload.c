// wx_chain_preload.c — 把 Agent WeChat 的对外 TCP 塞进路由器出口。
// 微信协议端直连 TCP、不认代理环境变量, 所以用 LD_PRELOAD 钩 connect():
// 链路: wx connect() -> 路由器 tailnet IP:1055 的 SOCKS5
//       -> 目标 host:port (从路由器家宽出口拨出)
// 编译: gcc -shared -fPIC -O2 -o wx_chain_preload.so wx_chain_preload.c -ldl -pthread
// 用法: WX_CHAIN_ROUTER=<路由器tailnet IP>:1055
//       LD_PRELOAD=$PWD/wx_chain_preload.so ./wx daemon start
// 环境: WX_CHAIN_ROUTER=host:port  必填, 路由器 SOCKS5 地址 (tailnet IP:1055)
//       WX_CHAIN_TUNNEL=host:port  可选; 本机不能直达 tailnet、只能经一个
//         HTTP 代理 CONNECT 过去时填那个代理地址, 先 CONNECT 到路由器
//         SOCKS5 再握手。不填 = 直连路由器 SOCKS5 (本机已加入同一
//         tailnet 的本地模式走这条)。
// 只钩 glibc 动态链接的 IPv4 connect/getaddrinfo; 静态链接程序钩不到。
// getaddrinfo 对 weixin/qq/wechat 域名返回 198.18.x.y 假 IP 并记住映射,
// connect 时按域名走 SOCKS 远程解析; 直拨真实 IP 的也走 SOCKS 按 IP 连。
// 本地/回环/出口代理网段直连不钩。
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <netdb.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static int (*real_connect)(int, const struct sockaddr *, socklen_t);
static int (*real_getaddrinfo)(const char *, const char *,
                               const struct addrinfo *, struct addrinfo **);
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
#define MAXMAP 256
static struct { uint32_t fake; char host[128]; } map[MAXMAP];
static int mapn = 0;

static void init_real(void) {
    if (!real_connect) real_connect = dlsym(RTLD_NEXT, "connect");
    if (!real_getaddrinfo) real_getaddrinfo = dlsym(RTLD_NEXT, "getaddrinfo");
}
static int is_wx_host(const char *h) {
    if (!h) return 0;
    size_t n = strlen(h);
    const char *suf[] = {".weixin.qq.com", ".qq.com", ".wechat.com",
                         "weixin.qq.com", "qq.com", "wechat.com"};
    for (int i = 0; i < 6; i++) {
        size_t m = strlen(suf[i]);
        if (n >= m && strcmp(h + n - m, suf[i]) == 0) return 1;
    }
    return 0;
}
int getaddrinfo(const char *node, const char *service,
                const struct addrinfo *hints, struct addrinfo **res) {
    init_real();
    if (!is_wx_host(node))
        return real_getaddrinfo(node, service, hints, res);
    pthread_mutex_lock(&lock);
    uint32_t fake = 0;
    for (int i = 0; i < mapn; i++)
        if (strcmp(map[i].host, node) == 0) fake = map[i].fake;
    if (!fake && mapn < MAXMAP) {
        fake = htonl(0xC6120001u + (uint32_t)mapn); // 198.18.0.1+
        map[mapn].fake = fake;
        snprintf(map[mapn].host, sizeof map[mapn].host, "%s", node);
        mapn++;
    }
    pthread_mutex_unlock(&lock);
    if (!fake) return real_getaddrinfo(node, service, hints, res);
    struct addrinfo *ai = calloc(1, sizeof *ai);
    struct sockaddr_in *sin = calloc(1, sizeof *sin);
    sin->sin_family = AF_INET;
    sin->sin_addr.s_addr = fake;
    sin->sin_port = htons(service ? (uint16_t)atoi(service) : 0);
    ai->ai_family = AF_INET;
    ai->ai_socktype = hints ? hints->ai_socktype : SOCK_STREAM;
    ai->ai_protocol = hints ? hints->ai_protocol : 0;
    ai->ai_addrlen = sizeof *sin;
    ai->ai_addr = (struct sockaddr *)sin;
    *res = ai;
    return 0;
}
static int sendall(int fd, const void *buf, size_t len) {
    const char *p = buf;
    while (len) {
        ssize_t n = send(fd, p, len, 0);
        if (n <= 0) return -1;
        p += n; len -= (size_t)n;
    }
    return 0;
}
static int recvall(int fd, void *buf, size_t len) {
    char *p = buf;
    while (len) {
        ssize_t n = recv(fd, p, len, 0);
        if (n <= 0) return -1;
        p += n; len -= (size_t)n;
    }
    return 0;
}
// 经链路连到 host:port, 成功返回已连接 fd, 失败 -1
static int chain_connect(const char *host, int port) {
    const char *router = getenv("WX_CHAIN_ROUTER");
    if (!router || !*router) return -1; // 没填路由器地址就 fail-closed
    char rhost[128]; int rport = 1055;
    snprintf(rhost, sizeof rhost, "%s", router);
    char *colon = strrchr(rhost, ':');
    if (colon) { *colon = 0; rport = atoi(colon + 1); }

    const char *tunnel = getenv("WX_CHAIN_TUNNEL");
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    struct timeval tv = {15, 0};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);

    if (tunnel && *tunnel && strcmp(tunnel, "direct") != 0) {
        // 本机不能直达 tailnet 时, 先经 HTTP 代理 CONNECT 到路由器 SOCKS5
        char thost[128] = ""; int tport = 3130;
        snprintf(thost, sizeof thost, "%s", tunnel);
        char *c = strrchr(thost, ':');
        if (c) { *c = 0; tport = atoi(c + 1); }
        if (!*thost) { close(fd); return -1; }
        struct addrinfo hints = {0}, *ai = NULL;
        hints.ai_family = AF_INET; hints.ai_socktype = SOCK_STREAM;
        char ps[16]; snprintf(ps, sizeof ps, "%d", tport);
        if (real_getaddrinfo(thost, ps, &hints, &ai) != 0 || !ai) {
            close(fd); return -1;
        }
        int rc = real_connect(fd, ai->ai_addr, ai->ai_addrlen);
        freeaddrinfo(ai);
        if (rc != 0) { close(fd); return -1; }
        char req[320];
        int n = snprintf(req, sizeof req,
                         "CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n\r\n",
                         rhost, rport, rhost, rport);
        if (sendall(fd, req, (size_t)n) != 0) { close(fd); return -1; }
        char buf[1024]; size_t used = 0;
        while (used < sizeof buf - 1) {
            ssize_t r = recv(fd, buf + used, sizeof buf - 1 - used, 0);
            if (r <= 0) { close(fd); return -1; }
            used += (size_t)r; buf[used] = 0;
            if (strstr(buf, "\r\n\r\n")) break;
        }
        if (!strstr(buf, " 200")) { close(fd); return -1; }
    } else {
        struct addrinfo hints = {0}, *ai = NULL;
        hints.ai_family = AF_INET; hints.ai_socktype = SOCK_STREAM;
        char ps[16]; snprintf(ps, sizeof ps, "%d", rport);
        if (real_getaddrinfo(rhost, ps, &hints, &ai) != 0 || !ai) {
            close(fd); return -1;
        }
        int rc = real_connect(fd, ai->ai_addr, ai->ai_addrlen);
        freeaddrinfo(ai);
        if (rc != 0) { close(fd); return -1; }
    }
    // SOCKS5 握手 (无认证), 域名模式远程解析
    unsigned char greet[3] = {5, 1, 0};
    if (sendall(fd, greet, 3) != 0) { close(fd); return -1; }
    unsigned char resp[2];
    if (recvall(fd, resp, 2) != 0 || resp[0] != 5 || resp[1] != 0) {
        close(fd); return -1;
    }
    size_t hl = strlen(host);
    unsigned char req[4 + 255 + 2];
    req[0] = 5; req[1] = 1; req[2] = 0; req[3] = 3; req[4] = (unsigned char)hl;
    memcpy(req + 5, host, hl);
    req[5 + hl] = (unsigned char)(port >> 8);
    req[6 + hl] = (unsigned char)port;
    if (sendall(fd, req, 7 + hl) != 0) { close(fd); return -1; }
    unsigned char head[4];
    if (recvall(fd, head, 4) != 0 || head[0] != 5 || head[1] != 0) {
        close(fd); return -1;
    }
    int skip = 0;
    if (head[3] == 1) skip = 4 + 2;
    else if (head[3] == 3) {
        unsigned char l;
        if (recvall(fd, &l, 1) != 0) { close(fd); return -1; }
        skip = l + 2;
    } else if (head[3] == 4) skip = 16 + 2;
    char sink[300];
    if (skip > 0 && recvall(fd, sink, (size_t)skip) != 0) {
        close(fd); return -1;
    }
    struct timeval zero = {0, 0};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &zero, sizeof zero);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &zero, sizeof zero);
    return fd;
}
int connect(int fd, const struct sockaddr *addr, socklen_t len) {
    init_real();
    if (!addr || addr->sa_family != AF_INET)
        return real_connect(fd, addr, len);
    const struct sockaddr_in *sin = (const struct sockaddr_in *)addr;
    uint32_t ip = ntohl(sin->sin_addr.s_addr);
    int port = ntohs(sin->sin_port);
    // 回环 / 本机出口代理网段 / 未指定: 直连
    if ((ip >> 24) == 127 || ip == 0 || (ip & 0xFFFFFFFCu) == 0xC6130000u)
        return real_connect(fd, addr, len);
    char host[128];
    pthread_mutex_lock(&lock);
    host[0] = 0;
    for (int i = 0; i < mapn; i++)
        if (map[i].fake == sin->sin_addr.s_addr)
            snprintf(host, sizeof host, "%s", map[i].host);
    pthread_mutex_unlock(&lock);
    if (!host[0]) {
        if ((ip & 0xFFFE0000u) == 0xC6120000u) // 198.18/15 假 IP 无映射
            return real_connect(fd, addr, len);
        inet_ntop(AF_INET, &sin->sin_addr, host, sizeof host);
    }
    int cfd = chain_connect(host, port);
    if (cfd < 0) { errno = ECONNREFUSED; return -1; } // fail-closed: 不回落坏出口直连
    if (dup2(cfd, fd) < 0) { close(cfd); errno = ECONNREFUSED; return -1; }
    close(cfd);
    return 0;
}
