# 微信出口：什么时候要走隧道、免费隧道备选

微信协议端（如 Agent WeChat）登录走原生长连协议
（`long.weixin.qq.com:80` 等），直连 TCP，不走 HTTP 代理。
机器出口 IP 被微信拒绝时，扫码登录会秒失败、二维码都生成不了。

**什么时候需要**：只有机器人跑在国外机器、出口 IP 被微信拒时
才需要换出口。机器本身在国内、能直连微信的，什么都不用弄。
QQ 等走官方接口的渠道一般不受影响，不必跟着绕。

## 首选：家里路由器当出口节点

最稳的是把家里路由器变成 Tailscale 出口节点，微信流量经家里
宽带出去，拿到国内宽带出口 IP，相对稳定、不用频繁重登。
支持 SSH 的小空间路由器（实测小米 AX3000T 原厂固件、保米家
不刷机）的完整做法见
[独立仓库 router-tailscale](https://github.com/KudouShinnyan/router-tailscale)；
已刷 OpenWrt 的直接装 Tailscale 插件。
没有公网 IP 也没关系，Tailscale 出口节点在 NAT 后面也能用。

### 本地模式怎么连路由器 SOCKS（实测拉码已通）

路由器脚本启动时带 `--socks5-server=0.0.0.0:1055`，即路由器在
tailnet 里开了一个 SOCKS5。跑微信的那台机器（本地模式/纯本地
都一样，不依赖智能体）这样连：

1. 这台机器装 Tailscale、加入和路由器同一个 tailnet
   （第一次加入要主人批准，见 [router-tailscale 说明](https://github.com/KudouShinnyan/router-tailscale) 第 3 节）。
   在 Tailscale 后台或 `tailscale status` 看路由器的
   tailnet IP（`100.x.x.x`）。
2. 先验 SOCKS 通不通、出口是不是家里宽带：

   ```sh
   curl --socks5-hostname <路由器tailnet IP>:1055 https://ifconfig.me
   ```

   返回家里宽带的公网 IP 就对了。`--socks5-hostname` 是远程
   解析域名，别用本地解析（本地 DNS 可能给假地址）。
3. 微信协议端直连 TCP、**不认** `ALL_PROXY`/`HTTPS_PROXY`
   之类代理环境变量，只设代理没用，要把它的流量硬塞进 SOCKS，
   两条路选一：
   - **全机走出口节点**（最简单）：`tailscale up
     --exit-node=<路由器设备名>`，整台机器流量都经家里宽带。
     代价是其他流量也绕一圈。
   - **只让微信走**：用本目录的
     [`wx_chain_preload.c`](wx_chain_preload.c)，`LD_PRELOAD`
     钩住协议端的 `connect()`/`getaddrinfo()`，微信域名先记成
     假 IP、连接时按域名经路由器 SOCKS5 远程解析拨出；
     回环/本地连接不钩，连不上 SOCKS 时直接失败、不回落到
     被拒的直连出口。编译和启动：

     ```sh
     gcc -shared -fPIC -O2 -o wx_chain_preload.so wx_chain_preload.c -ldl -pthread
     WX_CHAIN_ROUTER=<路由器tailnet IP>:1055 \
     LD_PRELOAD=$PWD/wx_chain_preload.so ./wx daemon start
     ```

     daemon 必须带 preload 启动；已经在跑的没带 preload 的
     daemon 先停掉重起。之后照常扫码登录（`/微信登录` 或
     `wx auth login --strategy qr`），登录 CLI 和 daemon 之间
     是本地回环、不受影响。
   - 本机不能直达 tailnet、只能经一个 HTTP 代理 CONNECT
     过去的环境（比如某些智能体沙箱）：preload 再加
     `WX_CHAIN_TUNNEL=<代理host:port>`，链路变成
     wx → HTTP 代理 CONNECT 路由器:1055 → SOCKS5 → 微信服务器。
     本地模式能直达 tailnet 的不用填这个。
4. 实测状态：这条链路已能拉出扫码登录二维码（说明微信服务器
   接受了家里宽带出口）；完整扫码登录等账号安全保护限制解除
   后验证，别把「能拉码」说成「已登录跑通」。

SOCKS5 无认证，只应让 tailnet 内的设备连到；不要把 1055
映射到公网，tailnet 里有不信任的设备时用 ACL 限制谁能连
路由器这个端口。

## 备选：免费隧道（实测记录，不保证可行）

没有路由器/设备可当出口时试过几条免费隧道，记录如下。
**注意：下面只有连通性实测，扫码登录都没真测过，
不确定能过微信风控，别当成已跑通的方案。**

### Cloudflare WARP（MASQUE 版）：TCP 能通，登录未测

- WARP 免费给 IPv4/IPv6 出口，但出口在国外（实测美国节点，
  Cloudflare IP 段），微信协议层握手和风控会不会拒，没测。
- WireGuard 版要直连 UDP，沙箱/受限网络里可能被拦；
  MASQUE（HTTP/2 over TCP 443）版可用 `usque` 注册免费账号跑。
  若机器本身只能经 HTTP 代理出网，usque 的 endpoint 要指到
  本地转发、并清掉代理环境变量；证书 pinning 严格模式可连，
  不必关校验。
- 实测：经 WARP SOCKS 连 `long.weixin.qq.com:80`、
  `short.weixin.qq.com:80`、`szlong.weixin.qq.com:80`，
  TCP 全部连上并保持打开（等客户端先说话，不被主动断）。
  这只说明 TCP 层没被断，不等于扫码登录能过——之前直连失败
  是协议层被拒，换国外出口不保证好转。

### Tor / VPN Gate / VPNBook：当时走不通

- Tor：经代理 CONNECT 中继后 TLS 握手全失败，bootstrap 卡住。
- VPN Gate：服务器列表拉不到。
- VPNBook：官网能开，但 OpenVPN 配置不在页面直链，没深挖。

这三条在当时的网络环境下没走通，不代表任何环境都不行，
但别指望开箱即用。

### Route64 IPv6 隧道：未测

Route64 给 IPv6 隧道出口，微信长连走不走 IPv6 不确定，
没实测。想试的先确认协议端会解析并连接 IPv6 地址，
再把 WireGuard 配置并入自己的代理客户端；
私钥只填本地，不要进仓库。

### 付费路子（提一句）

免费国内隧道基本没有：国内出口要实名付费，
最便宜的是国内轻量云一年几十块当出口，或国内住宅代理。
微信认国内 IP，国外节点大概率被拒，这点要有预期。

## 真试登录要注意

- 协议端长连直连 TCP、不认代理设置。只设代理环境变量没用，
  要用 exit node、TUN，或上面的 `LD_PRELOAD` preload 把流量
  硬塞进隧道/SOCKS；SOCKS 本身能用，前提是流量真进了 SOCKS。
- 出口 IP 老变微信容易踢、甚至触发风控；固定节点、别频繁换。
- 非官方协议本身有封号风险，换出口不证明风险更低；
  真试优先用可牺牲小号、低频，不要拿主力号探路。
- 隧道账号配置、WireGuard 私钥等凭证只存本地私有配置，
  不要进仓库、不要发群里。
