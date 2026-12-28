use std::{
    collections::{BTreeMap, HashMap, HashSet},
    net::SocketAddr,
    path::{Path, PathBuf},
    sync::Arc,
    time::Duration,
};

use anyhow::{Context, Result, bail};
use iroh::{
    Endpoint, EndpointAddr, EndpointId, RelayMode, SecretKey,
    endpoint::{Connection, RecvStream, SendStream, presets},
};
use serde::{Deserialize, Serialize};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt},
    net::{TcpListener, TcpStream},
    sync::{Mutex, RwLock, Semaphore},
};
use tokio_util::sync::CancellationToken;

pub const ALPN: &[u8] = b"deck/tcp/1";
pub const SVC_ALPN: &[u8] = b"deck/svc/1";
pub const VERSION: &str = env!("CARGO_PKG_VERSION");

const SVC_HEADER_MAX: usize = 64;
const CTL_HEADER_MAX: usize = 16 * 1024;
const CTL_BODY_MAX: usize = 64 * 1024;
const SVC_ACK_OK: u8 = 0;
const SVC_ACK_DENIED: u8 = 1;

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(untagged)]
pub enum ServiceSpec {
    Target(String),
    Detailed {
        target: String,
        #[serde(default)]
        allow: Vec<String>,
    },
}

impl ServiceSpec {
    pub fn target(&self) -> &str {
        match self {
            ServiceSpec::Target(t) => t,
            ServiceSpec::Detailed { target, .. } => target,
        }
    }

    pub fn allow(&self) -> &[String] {
        match self {
            ServiceSpec::Target(_) => &[],
            ServiceSpec::Detailed { allow, .. } => allow,
        }
    }
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
pub struct ForwardSpec {
    pub peer: String,
    pub service: String,
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct IrohConfig {
    #[serde(default)]
    pub allow: Vec<String>,
    #[serde(default)]
    pub peers: BTreeMap<String, String>,
    #[serde(default)]
    pub services: BTreeMap<String, ServiceSpec>,
    #[serde(default)]
    pub forwards: BTreeMap<String, ForwardSpec>,
}

#[derive(Debug, Clone)]
pub enum ServiceDecision {
    Allow(SocketAddr),
    Unauthorized,
    Unknown,
    BadTarget,
}

pub fn is_valid_service_name(name: &str) -> bool {
    let b = name.as_bytes();
    if b.is_empty() || b.len() > 32 {
        return false;
    }
    let first_ok = b[0].is_ascii_lowercase() || b[0].is_ascii_digit();
    first_ok
        && b.iter()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == b'_' || *c == b'-')
}

impl IrohConfig {
    pub fn load(path: &Path) -> Result<Self> {
        let text = match std::fs::read_to_string(path) {
            Ok(t) => t,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Self::default()),
            Err(e) => return Err(e).with_context(|| format!("reading {}", path.display())),
        };
        let cfg: IrohConfig =
            toml::from_str(&text).with_context(|| format!("parsing {}", path.display()))?;
        Ok(cfg)
    }

    pub fn parse(text: &str) -> Result<Self> {
        toml::from_str(text).context("parsing iroh config")
    }

    fn parse_allow_set(list: &[String]) -> HashSet<EndpointId> {
        list.iter()
            .filter_map(|s| s.trim().parse::<EndpointId>().ok())
            .collect()
    }

    pub fn global_allow_set(&self) -> HashSet<EndpointId> {
        Self::parse_allow_set(&self.allow)
    }

    pub fn is_globally_allowed(&self, peer: EndpointId) -> bool {
        self.global_allow_set().contains(&peer)
    }

    pub fn resolve_service_target(&self, name: &str, peer: EndpointId) -> ServiceDecision {
        if !is_valid_service_name(name) {
            return ServiceDecision::Unknown;
        }
        if !self.is_globally_allowed(peer) {
            return ServiceDecision::Unauthorized;
        }
        let Some(spec) = self.services.get(name) else {
            return ServiceDecision::Unknown;
        };
        let svc_allow = spec.allow();
        if !svc_allow.is_empty() && !Self::parse_allow_set(svc_allow).contains(&peer) {
            return ServiceDecision::Unauthorized;
        }
        match spec.target().trim().parse::<SocketAddr>() {
            Ok(addr) => ServiceDecision::Allow(addr),
            Err(_) => ServiceDecision::BadTarget,
        }
    }

    pub fn parsed_forwards(&self) -> BTreeMap<u16, ForwardSpec> {
        let mut out = BTreeMap::new();
        for (port_s, spec) in &self.forwards {
            if let Ok(port) = port_s.trim().parse::<u16>()
                && port > 0
                && is_valid_service_name(&spec.service)
            {
                out.insert(port, spec.clone());
            }
        }
        out
    }
}

pub fn resolve_peer(
    name_or_key: &str,
    cfg: &IrohConfig,
    inventory_path: Option<&Path>,
) -> Result<EndpointId> {
    let trimmed = name_or_key.trim();
    if let Ok(id) = trimmed.parse::<EndpointId>() {
        return Ok(id);
    }
    if let Some(raw) = cfg.peers.get(trimmed) {
        return raw
            .trim()
            .parse::<EndpointId>()
            .with_context(|| format!("bad iroh key for peer '{trimmed}'"));
    }
    if let Some(path) = inventory_path
        && let Ok(text) = std::fs::read_to_string(path)
        && let Ok(val) = text.parse::<toml::Value>()
        && let Some(raw) = val
            .get("hosts")
            .and_then(|h| h.get(trimmed))
            .and_then(|entry| entry.get("iroh"))
            .and_then(|v| v.as_str())
    {
        return raw
            .trim()
            .parse::<EndpointId>()
            .with_context(|| format!("bad iroh key in inventory for '{trimmed}'"));
    }
    bail!("unknown peer '{trimmed}' (pass a 64-hex endpoint id or configure [peers] / inventory.toml)")
}

pub fn preferred_port(host: EndpointId) -> u16 {
    let b = host.as_bytes();
    20000 + (u16::from_le_bytes([b[0], b[1]]) % 20000)
}

pub fn load_key(path: &Path) -> Result<SecretKey> {
    if let Ok(text) = std::fs::read_to_string(path) {
        return text.trim().parse().context("bad key file");
    }
    let key = SecretKey::generate();
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    write_private(path, &data_encoding_hex(&key.to_bytes()))?;
    Ok(key)
}

fn data_encoding_hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn ct_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

#[cfg(unix)]
fn write_private(path: &Path, text: &str) -> Result<()> {
    use std::os::unix::fs::OpenOptionsExt;
    let mut f = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?;
    std::io::Write::write_all(&mut f, text.as_bytes())?;
    Ok(())
}

#[cfg(not(unix))]
fn write_private(path: &Path, text: &str) -> Result<()> {
    let mut f = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)?;
    restrict_windows_acl(path);
    std::io::Write::write_all(&mut f, text.as_bytes())?;
    Ok(())
}

#[cfg(unix)]
pub fn write_private_atomic(path: &Path, text: &str) -> Result<()> {
    use std::os::unix::fs::OpenOptionsExt;
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let tmp = path.with_extension(format!("tmp.{}", std::process::id()));
    let _ = std::fs::remove_file(&tmp);
    let mut f = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&tmp)?;
    std::io::Write::write_all(&mut f, text.as_bytes())?;
    f.sync_all()?;
    drop(f);
    std::fs::rename(&tmp, path)?;
    Ok(())
}

#[cfg(not(unix))]
pub fn write_private_atomic(path: &Path, text: &str) -> Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let tmp = path.with_extension(format!("tmp.{}", std::process::id()));
    let _ = std::fs::remove_file(&tmp);
    let mut f = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&tmp)?;
    restrict_windows_acl(&tmp);
    std::io::Write::write_all(&mut f, text.as_bytes())?;
    f.sync_all()?;
    drop(f);
    if path.exists() {
        let _ = std::fs::remove_file(path);
    }
    std::fs::rename(&tmp, path)?;
    Ok(())
}

#[cfg(windows)]
fn restrict_windows_acl(path: &Path) {
    if let Ok(user) = std::env::var("USERNAME")
        && !user.is_empty()
    {
        use std::os::windows::process::CommandExt;
        let grant = format!("{user}:(F)");
        let _ = std::process::Command::new("icacls")
            .arg(path)
            .args(["/inheritance:r", "/grant:r", &grant])
            .creation_flags(0x0800_0000)
            .status();
    }
}

#[cfg(not(windows))]
#[allow(dead_code)]
fn restrict_windows_acl(_path: &Path) {}

pub fn init_crypto() {
    let _ = rustls::crypto::aws_lc_rs::default_provider().install_default();
}

pub async fn serve(key: SecretKey, target: SocketAddr, ready: impl FnOnce(EndpointId)) -> Result<()> {
    init_crypto();
    let endpoint = Endpoint::builder(presets::N0)
        .secret_key(key)
        .alpns(vec![ALPN.to_vec()])
        .bind()
        .await?;
    ready(endpoint.id());
    let conn_sem = Arc::new(Semaphore::new(64));
    let sem = Arc::new(Semaphore::new(256));
    while let Some(incoming) = endpoint.accept().await {
        let Ok(conn_permit) = conn_sem.clone().acquire_owned().await else {
            break;
        };
        let sem = sem.clone();
        tokio::spawn(async move {
            let _conn_permit = conn_permit;
            let Ok(Ok(conn)) =
                tokio::time::timeout(Duration::from_secs(30), async { incoming.accept()?.await })
                    .await
            else {
                return;
            };
            serve_deck_conn(conn, target, sem).await;
        });
    }
    Ok(())
}

async fn serve_deck_conn(conn: Connection, target: SocketAddr, sem: Arc<Semaphore>) {
    while let Ok((send, recv)) = conn.accept_bi().await {
        let Ok(permit) = sem.clone().acquire_owned().await else {
            break;
        };
        tokio::spawn(async move {
            let _permit = permit;
            if let Ok(Ok(tcp)) =
                tokio::time::timeout(Duration::from_secs(10), TcpStream::connect(target)).await
            {
                pipe(tcp, send, recv).await;
            }
        });
    }
}

async fn read_service_header(recv: &mut RecvStream) -> Result<String> {
    let mut buf = Vec::with_capacity(SVC_HEADER_MAX);
    let mut byte = [0u8; 1];
    loop {
        let n = recv.read(&mut byte).await?;
        if matches!(n, None | Some(0)) {
            bail!("eof before service header");
        }
        if byte[0] == b'\n' {
            break;
        }
        if buf.len() >= SVC_HEADER_MAX {
            bail!("service header too long");
        }
        buf.push(byte[0]);
    }
    let s = std::str::from_utf8(&buf).context("non-utf8 service header")?;
    Ok(s.trim_end_matches('\r').to_string())
}

async fn serve_svc_conn(conn: Connection, cfg: Arc<RwLock<IrohConfig>>, sem: Arc<Semaphore>) {
    let remote = conn.remote_id();
    if !cfg.read().await.is_globally_allowed(remote) {
        conn.close(1u32.into(), b"unauthorized");
        return;
    }
    while let Ok((mut send, mut recv)) = conn.accept_bi().await {
        let Ok(permit) = sem.clone().acquire_owned().await else {
            break;
        };
        let cfg = cfg.clone();
        tokio::spawn(async move {
            let _permit = permit;
            let Ok(Ok(svc)) =
                tokio::time::timeout(Duration::from_secs(10), read_service_header(&mut recv)).await
            else {
                let _ = send.write_all(&[SVC_ACK_DENIED]).await;
                let _ = send.finish();
                return;
            };
            let decision = cfg.read().await.resolve_service_target(&svc, remote);
            let target = match decision {
                ServiceDecision::Allow(addr) => addr,
                ServiceDecision::Unauthorized
                | ServiceDecision::Unknown
                | ServiceDecision::BadTarget => {
                    let _ = send.write_all(&[SVC_ACK_DENIED]).await;
                    let _ = send.finish();
                    return;
                }
            };
            match tokio::time::timeout(Duration::from_secs(10), TcpStream::connect(target)).await {
                Ok(Ok(tcp)) => {
                    if send.write_all(&[SVC_ACK_OK]).await.is_err() {
                        return;
                    }
                    pipe(tcp, send, recv).await;
                }
                _ => {
                    let _ = send.write_all(&[SVC_ACK_DENIED]).await;
                    let _ = send.finish();
                }
            }
        });
    }
}

async fn pipe(tcp: TcpStream, send: SendStream, recv: RecvStream) {
    let _ = tcp.set_nodelay(true);
    let (rd, wr) = tcp.into_split();
    pipe_rw(rd, wr, send, recv).await;
}

pub async fn pipe_rw<R, W>(mut rd: R, mut wr: W, mut send: SendStream, mut recv: RecvStream)
where
    R: AsyncRead + Unpin,
    W: AsyncWrite + Unpin,
{
    let up = async {
        let r = tokio::io::copy(&mut rd, &mut send).await;
        let _ = send.finish();
        r
    };
    let down = async {
        let r = tokio::io::copy(&mut recv, &mut wr).await;
        let _ = wr.shutdown().await;
        r
    };
    let _ = tokio::try_join!(up, down);
}

pub async fn pipe_stdio(mut send: SendStream, mut recv: RecvStream) {
    let mut stdin = tokio::io::stdin();
    let mut stdout = tokio::io::stdout();
    let mut up = std::pin::pin!(async {
        let r = tokio::io::copy(&mut stdin, &mut send).await;
        let _ = send.finish();
        r
    });
    let mut down = std::pin::pin!(async {
        let r = tokio::io::copy(&mut recv, &mut stdout).await;
        let _ = stdout.flush().await;
        r
    });
    tokio::select! {
        _ = &mut down => {}
        _ = &mut up => {
            let _ = down.await;
        }
    }
}

struct PeerForward {
    port: u16,
    cancel: CancellationToken,
    task: tokio::task::JoinHandle<()>,
}

#[derive(Default)]
struct SharedConn {
    conn: Mutex<Option<Arc<Connection>>>,
    reconnect: Mutex<()>,
}

pub struct Client {
    endpoint: Endpoint,
    ports: Mutex<HashMap<EndpointId, PeerForward>>,
    peer_conns: Mutex<HashMap<EndpointId, Arc<SharedConn>>>,
    svc_conns: Mutex<HashMap<EndpointId, Arc<SharedConn>>>,
}

impl Client {
    pub async fn new() -> Result<Arc<Self>> {
        init_crypto();
        let endpoint = Endpoint::bind(presets::N0).await?;
        Ok(Self::with_endpoint(endpoint))
    }

    pub async fn with_key(key: SecretKey) -> Result<Arc<Self>> {
        init_crypto();
        let endpoint = Endpoint::builder(presets::N0).secret_key(key).bind().await?;
        Ok(Self::with_endpoint(endpoint))
    }

    pub fn with_endpoint(endpoint: Endpoint) -> Arc<Self> {
        Arc::new(Self {
            endpoint,
            ports: Mutex::new(HashMap::new()),
            peer_conns: Mutex::new(HashMap::new()),
            svc_conns: Mutex::new(HashMap::new()),
        })
    }

    pub fn id(&self) -> EndpointId {
        self.endpoint.id()
    }

    pub fn endpoint(&self) -> &Endpoint {
        &self.endpoint
    }

    pub async fn open(self: &Arc<Self>, host: EndpointId) -> Result<u16> {
        self.open_to(host, EndpointAddr::from(host)).await
    }

    pub async fn open_to(self: &Arc<Self>, host: EndpointId, addr: EndpointAddr) -> Result<u16> {
        if host == self.endpoint.id() {
            bail!("cannot forward to self");
        }
        let mut ports = self.ports.lock().await;
        if let Some(pf) = ports.get(&host) {
            return Ok(pf.port);
        }
        let preferred = preferred_port(host);
        let mut bound = None;
        for offset in 0..=10u16 {
            if let Ok(l) = TcpListener::bind(("127.0.0.1", preferred.saturating_add(offset))).await
            {
                bound = Some(l);
                break;
            }
        }
        let listener = match bound {
            Some(l) => l,
            None => {
                eprintln!(
                    "deck-iroh: preferred ports {preferred}..={} busy; using ephemeral port",
                    preferred.saturating_add(10)
                );
                TcpListener::bind(("127.0.0.1", 0)).await?
            }
        };
        let port = listener.local_addr()?.port();
        let cancel = CancellationToken::new();
        let shared = self
            .peer_conns
            .lock()
            .await
            .entry(host)
            .or_insert_with(|| Arc::new(SharedConn::default()))
            .clone();
        let me = self.clone();
        let task_cancel = cancel.clone();
        let task = tokio::spawn(async move { me.forward(addr, listener, shared, task_cancel).await });
        ports.insert(
            host,
            PeerForward {
                port,
                cancel,
                task,
            },
        );
        Ok(port)
    }

    pub async fn close(&self, host: EndpointId) -> bool {
        let removed = self.ports.lock().await.remove(&host);
        self.peer_conns.lock().await.remove(&host);
        if let Some(pf) = removed {
            pf.cancel.cancel();
            let _ = pf.task.await;
            return true;
        }
        false
    }

    pub async fn active_peers(&self) -> BTreeMap<String, u16> {
        self.ports
            .lock()
            .await
            .iter()
            .map(|(id, pf)| (id.to_string(), pf.port))
            .collect()
    }

    pub async fn open_service_stream(
        self: &Arc<Self>,
        host: EndpointId,
        service: &str,
    ) -> Result<(SendStream, RecvStream)> {
        self.open_service_stream_to(host, EndpointAddr::from(host), service)
            .await
    }

    pub async fn open_service_stream_to(
        self: &Arc<Self>,
        host: EndpointId,
        addr: EndpointAddr,
        service: &str,
    ) -> Result<(SendStream, RecvStream)> {
        if !is_valid_service_name(service) {
            bail!("invalid service name '{service}'");
        }
        let shared = self
            .svc_conns
            .lock()
            .await
            .entry(host)
            .or_insert_with(|| Arc::new(SharedConn::default()))
            .clone();
        let (mut send, mut recv, conn) = self.stream_alpn(addr, SVC_ALPN, &shared).await?;
        let header = format!("{service}\n");
        if let Err(e) = send.write_all(header.as_bytes()).await {
            invalidate_conn(&shared, &conn).await;
            return Err(e.into());
        }
        let mut ack = [0u8; 1];
        match tokio::time::timeout(Duration::from_secs(10), recv.read_exact(&mut ack)).await {
            Ok(Ok(())) => {}
            Ok(Err(e)) => {
                invalidate_conn(&shared, &conn).await;
                return Err(anyhow::Error::from(e).context("service handshake failed"));
            }
            Err(e) => {
                invalidate_conn(&shared, &conn).await;
                return Err(anyhow::Error::from(e).context("service handshake timed out"));
            }
        }
        match ack[0] {
            SVC_ACK_OK => Ok((send, recv)),
            SVC_ACK_DENIED => bail!("service '{service}' rejected (unauthorized or unavailable)"),
            other => bail!("unexpected service handshake ack: {other}"),
        }
    }

    async fn forward(
        self: Arc<Self>,
        addr: EndpointAddr,
        listener: TcpListener,
        shared: Arc<SharedConn>,
        cancel: CancellationToken,
    ) {
        loop {
            tokio::select! {
                _ = cancel.cancelled() => break,
                accepted = listener.accept() => {
                    let Ok((tcp, _)) = accepted else { break };
                    let (me, shared, addr) = (self.clone(), shared.clone(), addr.clone());
                    tokio::spawn(async move {
                        if let Ok((send, recv, _)) = me.stream_alpn(addr, ALPN, &shared).await {
                            pipe(tcp, send, recv).await;
                        }
                    });
                }
            }
        }
    }

    async fn stream_alpn(
        &self,
        addr: EndpointAddr,
        alpn: &[u8],
        shared: &SharedConn,
    ) -> Result<(SendStream, RecvStream, Arc<Connection>)> {
        let prev = shared.conn.lock().await.clone();
        if let Some(existing) = prev.as_ref()
            && let Ok((send, recv)) = existing.open_bi().await
        {
            return Ok((send, recv, existing.clone()));
        }
        let _guard = shared.reconnect.lock().await;
        let cur = shared.conn.lock().await.clone();
        if let Some(c) = cur.filter(|c| !prev.as_ref().is_some_and(|p| Arc::ptr_eq(p, c)))
            && let Ok((send, recv)) = c.open_bi().await
        {
            return Ok((send, recv, c));
        }
        let fresh = Arc::new(
            tokio::time::timeout(Duration::from_secs(30), self.endpoint.connect(addr, alpn))
                .await
                .context("iroh connect timed out")??,
        );
        let (send, recv) = fresh.open_bi().await?;
        *shared.conn.lock().await = Some(fresh.clone());
        Ok((send, recv, fresh))
    }
}

async fn invalidate_conn(shared: &SharedConn, failed: &Arc<Connection>) {
    let mut slot = shared.conn.lock().await;
    if slot.as_ref().is_some_and(|c| Arc::ptr_eq(c, failed)) {
        *slot = None;
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CtlInfo {
    pub pid: u32,
    pub port: u16,
    pub token: String,
    pub version: String,
    pub id: String,
}

pub struct DaemonOptions {
    pub key_path: PathBuf,
    pub target: SocketAddr,
    pub id_file: PathBuf,
    pub config_path: PathBuf,
    pub ctl_file: PathBuf,
    pub inventory_path: Option<PathBuf>,
    pub relay_mode: Option<RelayMode>,
    pub shutdown: CancellationToken,
}

struct ActiveStaticForward {
    spec: ForwardSpec,
    cancel: CancellationToken,
    task: tokio::task::JoinHandle<()>,
}

struct DaemonState {
    client: Arc<Client>,
    cfg: Arc<RwLock<IrohConfig>>,
    config_path: PathBuf,
    inventory_path: Option<PathBuf>,
    token: String,
    shutdown: CancellationToken,
    static_forwards: Mutex<BTreeMap<u16, ActiveStaticForward>>,
}

impl DaemonState {
    async fn reconcile_forwards(&self) {
        let (desired, cfg_snap) = {
            let guard = self.cfg.read().await;
            (guard.parsed_forwards(), guard.clone())
        };
        let mut active = self.static_forwards.lock().await;
        let to_remove: Vec<u16> = active
            .iter()
            .filter(|(port, cur)| desired.get(port) != Some(&cur.spec))
            .map(|(port, _)| *port)
            .collect();
        for port in to_remove {
            if let Some(old) = active.remove(&port) {
                old.cancel.cancel();
                let _ = old.task.await;
            }
        }
        for (port, spec) in desired {
            if active.contains_key(&port) {
                continue;
            }
            let peer = match resolve_peer(&spec.peer, &cfg_snap, self.inventory_path.as_deref()) {
                Ok(id) => id,
                Err(e) => {
                    eprintln!("deck-iroh: forward :{port} skipped ({e})");
                    continue;
                }
            };
            let listener = match TcpListener::bind(("127.0.0.1", port)).await {
                Ok(l) => l,
                Err(e) => {
                    eprintln!("deck-iroh: forward :{port} bind failed ({e})");
                    continue;
                }
            };
            let cancel = CancellationToken::new();
            let cancel_task = cancel.clone();
            let client = self.client.clone();
            let service = spec.service.clone();
            let task = tokio::spawn(async move {
                loop {
                    tokio::select! {
                        _ = cancel_task.cancelled() => break,
                        accepted = listener.accept() => {
                            let Ok((tcp, _)) = accepted else { break };
                            let (client, service) = (client.clone(), service.clone());
                            tokio::spawn(async move {
                                if let Ok((send, recv)) = client.open_service_stream(peer, &service).await {
                                    pipe(tcp, send, recv).await;
                                }
                            });
                        }
                    }
                }
            });
            active.insert(port, ActiveStaticForward { spec, cancel, task });
        }
    }

    async fn status_json(&self) -> serde_json::Value {
        let cfg = self.cfg.read().await;
        let peers = self.client.active_peers().await;
        let forwards: BTreeMap<String, ForwardSpec> = self
            .static_forwards
            .lock()
            .await
            .iter()
            .map(|(p, f)| (p.to_string(), f.spec.clone()))
            .collect();
        let services: Vec<String> = cfg.services.keys().cloned().collect();
        let allow_count = cfg.global_allow_set().len();
        serde_json::json!({
            "version": VERSION,
            "id": self.client.id().to_string(),
            "pid": std::process::id(),
            "peers": peers,
            "forwards": forwards,
            "services": services,
            "allow_count": allow_count,
        })
    }
}

pub async fn run_daemon(
    opts: DaemonOptions,
    ready: impl FnOnce(CtlInfo),
) -> Result<()> {
    init_crypto();
    let cfg = IrohConfig::load(&opts.config_path)?;
    let key = load_key(&opts.key_path)?;
    let mut builder = Endpoint::builder(presets::N0)
        .secret_key(key)
        .alpns(vec![ALPN.to_vec(), SVC_ALPN.to_vec()]);
    if let Some(rm) = opts.relay_mode {
        builder = builder.relay_mode(rm);
    }
    let endpoint = builder.bind().await?;
    let id = endpoint.id();
    let _ = write_private_atomic(&opts.id_file, &format!("{id}\n"));

    let client = Client::with_endpoint(endpoint.clone());
    let state = Arc::new(DaemonState {
        client,
        cfg: Arc::new(RwLock::new(cfg)),
        config_path: opts.config_path.clone(),
        inventory_path: opts.inventory_path.clone(),
        token: data_encoding_hex(&SecretKey::generate().to_bytes()),
        shutdown: opts.shutdown.clone(),
        static_forwards: Mutex::new(BTreeMap::new()),
    });
    state.reconcile_forwards().await;

    let ctl_listener = TcpListener::bind(("127.0.0.1", 0)).await?;
    let ctl_port = ctl_listener.local_addr()?.port();
    let info = CtlInfo {
        pid: std::process::id(),
        port: ctl_port,
        token: state.token.clone(),
        version: VERSION.to_string(),
        id: id.to_string(),
    };
    write_private_atomic(&opts.ctl_file, &serde_json::to_string_pretty(&info)?)?;

    let ctl_state = state.clone();
    let ctl_shutdown = opts.shutdown.clone();
    tokio::spawn(async move {
        serve_control(ctl_listener, ctl_state, ctl_shutdown).await;
    });

    ready(info);

    let conn_sem = Arc::new(Semaphore::new(64));
    let sem = Arc::new(Semaphore::new(256));
    let target = opts.target;
    let shutdown = opts.shutdown;
    loop {
        tokio::select! {
            _ = shutdown.cancelled() => break,
            incoming = endpoint.accept() => {
                let Some(incoming) = incoming else { break };
                let Ok(conn_permit) = conn_sem.clone().acquire_owned().await else {
                    break;
                };
                let sem = sem.clone();
                let cfg = state.cfg.clone();
                tokio::spawn(async move {
                    let _conn_permit = conn_permit;
                    let Ok(Ok(conn)) =
                        tokio::time::timeout(Duration::from_secs(30), async { incoming.accept()?.await }).await
                    else {
                        return;
                    };
                    let alpn = conn.alpn().to_vec();
                    if alpn == ALPN {
                        serve_deck_conn(conn, target, sem).await;
                    } else if alpn == SVC_ALPN {
                        serve_svc_conn(conn, cfg, sem).await;
                    } else {
                        conn.close(2u32.into(), b"unknown alpn");
                    }
                });
            }
        }
    }

    let drained: Vec<ActiveStaticForward> = state
        .static_forwards
        .lock()
        .await
        .split_off(&0)
        .into_values()
        .collect();
    for fwd in drained {
        fwd.cancel.cancel();
        let _ = fwd.task.await;
    }
    endpoint.close().await;
    Ok(())
}

async fn serve_control(listener: TcpListener, state: Arc<DaemonState>, shutdown: CancellationToken) {
    loop {
        tokio::select! {
            _ = shutdown.cancelled() => break,
            accepted = listener.accept() => {
                let Ok((tcp, _)) = accepted else { break };
                let state = state.clone();
                tokio::spawn(async move {
                    let _ = handle_control_conn(tcp, state).await;
                });
            }
        }
    }
}

async fn read_http_request(
    tcp: &mut TcpStream,
) -> Result<(String, String, HashMap<String, String>, Vec<u8>)> {
    let mut buf = Vec::with_capacity(1024);
    let mut chunk = [0u8; 1024];
    let header_end = loop {
        if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break pos;
        }
        if buf.len() >= CTL_HEADER_MAX {
            bail!("headers too large");
        }
        let n = tokio::time::timeout(Duration::from_secs(5), tcp.read(&mut chunk))
            .await
            .context("header read timeout")??;
        if n == 0 {
            bail!("connection closed");
        }
        buf.extend_from_slice(&chunk[..n]);
    };
    let head_str = std::str::from_utf8(&buf[..header_end]).context("bad headers utf8")?;
    let mut leftover = buf[header_end + 4..].to_vec();
    let mut lines = head_str.split("\r\n");
    let req_line = lines.next().context("missing request line")?;
    let mut parts = req_line.split_whitespace();
    let method = parts.next().context("missing method")?.to_string();
    let path = parts.next().context("missing path")?.to_string();
    let mut headers = HashMap::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }
    let content_len: usize = headers
        .get("content-length")
        .and_then(|v| v.parse().ok())
        .unwrap_or(0);
    if content_len > CTL_BODY_MAX {
        bail!("body too large");
    }
    while leftover.len() < content_len {
        let n = tokio::time::timeout(Duration::from_secs(5), tcp.read(&mut chunk))
            .await
            .context("body read timeout")??;
        if n == 0 {
            break;
        }
        leftover.extend_from_slice(&chunk[..n]);
    }
    Ok((method, path, headers, leftover))
}

async fn write_json_resp(tcp: &mut TcpStream, status: u16, reason: &str, body: &serde_json::Value) -> Result<()> {
    let bytes = serde_json::to_vec(body)?;
    let head = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        bytes.len()
    );
    tcp.write_all(head.as_bytes()).await?;
    tcp.write_all(&bytes).await?;
    tcp.flush().await?;
    Ok(())
}

async fn handle_control_conn(mut tcp: TcpStream, state: Arc<DaemonState>) -> Result<()> {
    let (method, path, headers, body) = read_http_request(&mut tcp).await?;
    let expected = format!("Bearer {}", state.token);
    let auth = headers.get("authorization").map(String::as_str).unwrap_or("");
    if !ct_eq(auth.as_bytes(), expected.as_bytes()) {
        write_json_resp(&mut tcp, 401, "Unauthorized", &serde_json::json!({"error": "unauthorized"})).await?;
        return Ok(());
    }
    match (method.as_str(), path.as_str()) {
        ("GET", "/status") => {
            let status = state.status_json().await;
            write_json_resp(&mut tcp, 200, "OK", &status).await?;
        }
        ("POST", "/open") => {
            let Ok(v) = serde_json::from_slice::<serde_json::Value>(&body) else {
                write_json_resp(&mut tcp, 400, "Bad Request", &serde_json::json!({"error": "bad json"})).await?;
                return Ok(());
            };
            let Some(key_s) = v.get("key").and_then(|x| x.as_str()) else {
                write_json_resp(&mut tcp, 400, "Bad Request", &serde_json::json!({"error": "missing key"})).await?;
                return Ok(());
            };
            let Ok(host) = key_s.trim().parse::<EndpointId>() else {
                write_json_resp(&mut tcp, 400, "Bad Request", &serde_json::json!({"error": "invalid key"})).await?;
                return Ok(());
            };
            match state.client.open(host).await {
                Ok(port) => {
                    write_json_resp(
                        &mut tcp,
                        200,
                        "OK",
                        &serde_json::json!({"port": port, "url": format!("http://127.0.0.1:{port}")}),
                    )
                    .await?;
                }
                Err(e) => {
                    write_json_resp(
                        &mut tcp,
                        400,
                        "Bad Request",
                        &serde_json::json!({"error": format!("{e:#}")}),
                    )
                    .await?;
                }
            }
        }
        ("POST", "/close") => {
            let Ok(v) = serde_json::from_slice::<serde_json::Value>(&body) else {
                write_json_resp(&mut tcp, 400, "Bad Request", &serde_json::json!({"error": "bad json"})).await?;
                return Ok(());
            };
            let Some(key_s) = v.get("key").and_then(|x| x.as_str()) else {
                write_json_resp(&mut tcp, 400, "Bad Request", &serde_json::json!({"error": "missing key"})).await?;
                return Ok(());
            };
            let Ok(host) = key_s.trim().parse::<EndpointId>() else {
                write_json_resp(&mut tcp, 400, "Bad Request", &serde_json::json!({"error": "invalid key"})).await?;
                return Ok(());
            };
            let closed = state.client.close(host).await;
            write_json_resp(&mut tcp, 200, "OK", &serde_json::json!({"closed": closed})).await?;
        }
        ("POST", "/reload") => match IrohConfig::load(&state.config_path) {
            Ok(fresh) => {
                *state.cfg.write().await = fresh;
                state.reconcile_forwards().await;
                write_json_resp(&mut tcp, 200, "OK", &serde_json::json!({"ok": true})).await?;
            }
            Err(e) => {
                write_json_resp(
                    &mut tcp,
                    500,
                    "Internal Server Error",
                    &serde_json::json!({"error": format!("{e:#}")}),
                )
                .await?;
            }
        },
        ("POST", "/shutdown") => {
            write_json_resp(&mut tcp, 200, "OK", &serde_json::json!({"ok": true})).await?;
            let shutdown = state.shutdown.clone();
            tokio::spawn(async move {
                tokio::time::sleep(Duration::from_millis(50)).await;
                shutdown.cancel();
            });
        }
        ("POST", "/dial") => {
            let Some(key_s) = headers.get("x-deck-key") else {
                write_json_resp(&mut tcp, 400, "Bad Request", &serde_json::json!({"error": "missing x-deck-key"})).await?;
                return Ok(());
            };
            let Some(service) = headers.get("x-deck-service") else {
                write_json_resp(&mut tcp, 400, "Bad Request", &serde_json::json!({"error": "missing x-deck-service"})).await?;
                return Ok(());
            };
            let Ok(host) = key_s.trim().parse::<EndpointId>() else {
                write_json_resp(&mut tcp, 400, "Bad Request", &serde_json::json!({"error": "invalid x-deck-key"})).await?;
                return Ok(());
            };
            match state.client.open_service_stream(host, service.trim()).await {
                Ok((mut send, recv)) => {
                    tcp.write_all(b"HTTP/1.1 200 OK\r\n\r\n").await?;
                    tcp.flush().await?;
                    if !body.is_empty() {
                        send.write_all(&body).await?;
                    }
                    pipe(tcp, send, recv).await;
                }
                Err(e) => {
                    let msg = format!("{e:#}");
                    let (code, reason) = if msg.contains("rejected") {
                        (403, "Forbidden")
                    } else {
                        (502, "Bad Gateway")
                    };
                    write_json_resp(&mut tcp, code, reason, &serde_json::json!({"error": msg})).await?;
                }
            }
        }
        _ => {
            write_json_resp(&mut tcp, 404, "Not Found", &serde_json::json!({"error": "not found"})).await?;
        }
    }
    Ok(())
}

pub fn read_ctl(path: &Path) -> Result<CtlInfo> {
    let text = std::fs::read_to_string(path).with_context(|| format!("reading {}", path.display()))?;
    serde_json::from_str(&text).with_context(|| format!("parsing {}", path.display()))
}

pub async fn ctl_request(ctl: &CtlInfo, method: &str, path: &str, body: Option<&str>) -> Result<(u16, String)> {
    let mut tcp = tokio::time::timeout(
        Duration::from_secs(2),
        TcpStream::connect(("127.0.0.1", ctl.port)),
    )
    .await
    .context("daemon control connect timeout")??;
    let payload = body.unwrap_or("");
    let req = format!(
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nAuthorization: Bearer {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{payload}",
        ctl.port,
        ctl.token,
        payload.len()
    );
    tcp.write_all(req.as_bytes()).await?;
    let mut resp = Vec::new();
    tcp.read_to_end(&mut resp).await?;
    let text = String::from_utf8_lossy(&resp);
    let (head, body_out) = text.split_once("\r\n\r\n").unwrap_or((&text, ""));
    let code = head
        .lines()
        .next()
        .and_then(|l| l.split_whitespace().nth(1))
        .and_then(|c| c.parse::<u16>().ok())
        .unwrap_or(0);
    Ok((code, body_out.to_string()))
}

pub async fn dial_via_daemon(
    ctl: &CtlInfo,
    host: EndpointId,
    service: &str,
) -> std::result::Result<(TcpStream, Vec<u8>), (bool, anyhow::Error)> {
    let mut tcp = match tokio::time::timeout(
        Duration::from_secs(2),
        TcpStream::connect(("127.0.0.1", ctl.port)),
    )
    .await
    {
        Ok(Ok(s)) => s,
        Ok(Err(e)) => return Err((false, e.into())),
        Err(e) => return Err((false, e.into())),
    };
    let _ = tcp.set_nodelay(true);
    let req = format!(
        "POST /dial HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nAuthorization: Bearer {}\r\nX-Deck-Key: {host}\r\nX-Deck-Service: {service}\r\nContent-Length: 0\r\n\r\n",
        ctl.port, ctl.token
    );
    if let Err(e) = tcp.write_all(req.as_bytes()).await {
        return Err((false, e.into()));
    }
    let mut buf = Vec::with_capacity(512);
    let mut chunk = [0u8; 512];
    let header_end = loop {
        if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break pos;
        }
        if buf.len() >= CTL_HEADER_MAX {
            return Err((true, anyhow::anyhow!("daemon response headers too large")));
        }
        match tokio::time::timeout(Duration::from_secs(35), tcp.read(&mut chunk)).await {
            Ok(Ok(0)) => return Err((false, anyhow::anyhow!("daemon closed connection"))),
            Ok(Ok(n)) => buf.extend_from_slice(&chunk[..n]),
            Ok(Err(e)) => return Err((false, e.into())),
            Err(e) => return Err((true, e.into())),
        }
    };
    let head = String::from_utf8_lossy(&buf[..header_end]);
    let code = head
        .lines()
        .next()
        .and_then(|l| l.split_whitespace().nth(1))
        .and_then(|c| c.parse::<u16>().ok())
        .unwrap_or(0);
    let leftover = buf[header_end + 4..].to_vec();
    if code == 200 {
        Ok((tcp, leftover))
    } else if code == 401 {
        Err((false, anyhow::anyhow!("stale daemon control token")))
    } else {
        let mut msg = String::from_utf8_lossy(&leftover).to_string();
        if msg.len() < 4096 {
            let mut rest = Vec::new();
            let _ = tokio::time::timeout(Duration::from_secs(1), tcp.read_to_end(&mut rest)).await;
            msg.push_str(&String::from_utf8_lossy(&rest));
        }
        Err((true, anyhow::anyhow!("daemon dial HTTP {code}: {}", msg.trim())))
    }
}

#[cfg(target_os = "android")]
mod android {
    use std::sync::{Arc, OnceLock};

    use jni::{
        JNIEnv,
        objects::{JClass, JString},
        sys::jint,
    };

    use super::Client;

    static RT: OnceLock<Result<tokio::runtime::Runtime, String>> = OnceLock::new();
    static CLIENT: tokio::sync::OnceCell<Arc<Client>> = tokio::sync::OnceCell::const_new();

    #[unsafe(no_mangle)]
    pub extern "system" fn Java_dev_deck_app_Tunnel_open(
        mut env: JNIEnv,
        _: JClass,
        key: JString,
    ) -> jint {
        let key: String = match env.get_string(&key) {
            Ok(s) => s.into(),
            Err(_) => return -1,
        };
        let rt = match RT.get_or_init(|| {
            tokio::runtime::Builder::new_multi_thread()
                .enable_all()
                .build()
                .map_err(|e| format!("{e:#}"))
        }) {
            Ok(rt) => rt,
            Err(msg) => {
                let _ = env.throw_new("java/io/IOException", msg);
                return -1;
            }
        };
        let res = rt.block_on(async {
            let host = key.parse()?;
            let client = CLIENT.get_or_try_init(|| Client::new()).await?.clone();
            client.open(host).await
        });
        match res {
            Ok(port) => port as jint,
            Err(e) => {
                let _ = env.throw_new("java/io/IOException", format!("{e:#}"));
                -1
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[test]
    fn prefers_post_quantum_x25519_mlkem768() {
        init_crypto();
        let provider = rustls::crypto::aws_lc_rs::default_provider();
        assert_eq!(provider.kx_groups[0].name(), rustls::NamedGroup::X25519MLKEM768);
    }

    #[test]
    fn service_name_and_allowlist_rules() {
        let p1 = SecretKey::generate().public();
        let p2 = SecretKey::generate().public();
        let p3 = SecretKey::generate().public();
        let cfg = IrohConfig::parse(&format!(
            r#"
allow = ["{p1}", "{p2}"]
[services]
ssh = "127.0.0.1:22"
llm-proxy = {{ target = "127.0.0.1:4000", allow = ["{p1}"] }}
"#
        ))
        .unwrap();
        assert!(matches!(cfg.resolve_service_target("ssh", p1), ServiceDecision::Allow(_)));
        assert!(matches!(cfg.resolve_service_target("ssh", p2), ServiceDecision::Allow(_)));
        assert!(matches!(cfg.resolve_service_target("ssh", p3), ServiceDecision::Unauthorized));
        assert!(matches!(cfg.resolve_service_target("llm-proxy", p1), ServiceDecision::Allow(_)));
        assert!(matches!(cfg.resolve_service_target("llm-proxy", p2), ServiceDecision::Unauthorized));
        assert!(matches!(cfg.resolve_service_target("nope", p1), ServiceDecision::Unknown));
        assert!(!is_valid_service_name("../ssh"));
    }

    async fn echo_server() -> (SocketAddr, Arc<AtomicUsize>, CancellationToken) {
        let listener = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
        let addr = listener.local_addr().unwrap();
        let hits = Arc::new(AtomicUsize::new(0));
        let cancel = CancellationToken::new();
        let (h, c) = (hits.clone(), cancel.clone());
        tokio::spawn(async move {
            loop {
                tokio::select! {
                    _ = c.cancelled() => break,
                    Ok((mut sock, _)) = listener.accept() => {
                        h.fetch_add(1, Ordering::SeqCst);
                        tokio::spawn(async move {
                            let mut buf = [0u8; 64];
                            while let Ok(n) = sock.read(&mut buf).await {
                                if n == 0 || sock.write_all(&buf[..n]).await.is_err() {
                                    break;
                                }
                            }
                        });
                    }
                }
            }
        });
        (addr, hits, cancel)
    }

    #[tokio::test]
    async fn svc_alpn_enforces_allowlist_and_reload() {
        init_crypto();
        let (echo_addr, hits, echo_cancel) = echo_server().await;
        let srv_key = SecretKey::generate();
        let good_key = SecretKey::generate();
        let bad_key = SecretKey::generate();
        let dir = std::env::temp_dir().join(format!("deck-iroh-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let cfg_path = dir.join("iroh.toml");
        std::fs::write(
            &cfg_path,
            format!(
                "allow = [\"{}\"]\n[services]\necho = \"{echo_addr}\"\n",
                good_key.public()
            ),
        )
        .unwrap();

        let ep_srv = Endpoint::builder(presets::N0)
            .secret_key(srv_key)
            .alpns(vec![ALPN.to_vec(), SVC_ALPN.to_vec()])
            .relay_mode(RelayMode::Disabled)
            .bind()
            .await
            .unwrap();
        let srv_addr = ep_srv.addr();
        let srv_id = ep_srv.id();
        let cfg = Arc::new(RwLock::new(IrohConfig::load(&cfg_path).unwrap()));
        let sem = Arc::new(Semaphore::new(16));
        let cfg_srv = cfg.clone();
        let ep_srv_task = ep_srv.clone();
        let srv_handle = tokio::spawn(async move {
            while let Some(inc) = ep_srv_task.accept().await {
                let (cfg, sem) = (cfg_srv.clone(), sem.clone());
                tokio::spawn(async move {
                    if let Ok(conn) = inc.accept().unwrap().await {
                        serve_svc_conn(conn, cfg, sem).await;
                    }
                });
            }
        });

        let ep_good = Endpoint::builder(presets::N0)
            .secret_key(good_key.clone())
            .relay_mode(RelayMode::Disabled)
            .bind()
            .await
            .unwrap();
        let c_good = Client::with_endpoint(ep_good);
        let (mut send, mut recv) = c_good
            .open_service_stream_to(srv_id, srv_addr.clone(), "echo")
            .await
            .unwrap();
        send.write_all(b"ping").await.unwrap();
        let mut out = [0u8; 4];
        recv.read_exact(&mut out).await.unwrap();
        assert_eq!(&out, b"ping");
        assert_eq!(hits.load(Ordering::SeqCst), 1);

        let ep_bad = Endpoint::builder(presets::N0)
            .secret_key(bad_key.clone())
            .relay_mode(RelayMode::Disabled)
            .bind()
            .await
            .unwrap();
        let c_bad = Client::with_endpoint(ep_bad);
        assert!(
            c_bad
                .open_service_stream_to(srv_id, srv_addr.clone(), "echo")
                .await
                .is_err()
        );
        assert_eq!(hits.load(Ordering::SeqCst), 1);

        // Reload to add bad_key and verify it now succeeds without restarting endpoint.
        std::fs::write(
            &cfg_path,
            format!(
                "allow = [\"{}\", \"{}\"]\n[services]\necho = \"{echo_addr}\"\n",
                good_key.public(),
                bad_key.public()
            ),
        )
        .unwrap();
        *cfg.write().await = IrohConfig::load(&cfg_path).unwrap();
        let (mut send2, mut recv2) = c_bad
            .open_service_stream_to(srv_id, srv_addr, "echo")
            .await
            .unwrap();
        send2.write_all(b"pong").await.unwrap();
        recv2.read_exact(&mut out).await.unwrap();
        assert_eq!(&out, b"pong");
        assert_eq!(hits.load(Ordering::SeqCst), 2);

        srv_handle.abort();
        echo_cancel.cancel();
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn control_api_auth_open_idempotent_self_reject_close_and_reload() {
        let dir = std::env::temp_dir().join(format!(
            "deck-iroh-ctl-test-{}-{}",
            std::process::id(),
            SecretKey::generate().public().to_string()[..8].to_string()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let cfg_path = dir.join("iroh.toml");
        std::fs::write(&cfg_path, "allow = []\n").unwrap();
        let ctl_file = dir.join("iroh-ctl.json");
        let (tx, rx) = tokio::sync::oneshot::channel();
        let shutdown = CancellationToken::new();
        let opts = DaemonOptions {
            key_path: dir.join("iroh.key"),
            target: "127.0.0.1:8788".parse().unwrap(),
            id_file: dir.join("iroh.id"),
            config_path: cfg_path.clone(),
            ctl_file: ctl_file.clone(),
            inventory_path: None,
            relay_mode: Some(RelayMode::Disabled),
            shutdown: shutdown.clone(),
        };
        let handle = tokio::spawn(async move {
            run_daemon(opts, move |info| {
                let _ = tx.send(info);
            })
            .await
        });
        let info = tokio::time::timeout(Duration::from_secs(10), rx)
            .await
            .unwrap()
            .unwrap();

        // Wrong token rejected with 401.
        let mut bad = info.clone();
        bad.token = "0".repeat(64);
        let (code, _) = ctl_request(&bad, "GET", "/status", None).await.unwrap();
        assert_eq!(code, 401);

        // Self key rejected with 400.
        let (code, _) = ctl_request(
            &info,
            "POST",
            "/open",
            Some(&format!(r#"{{"key":"{}"}}"#, info.id)),
        )
        .await
        .unwrap();
        assert_eq!(code, 400);

        // Idempotent open returns the exact same port.
        let peer = SecretKey::generate().public();
        let body = format!(r#"{{"key":"{peer}"}}"#);
        let (c1, r1) = ctl_request(&info, "POST", "/open", Some(&body)).await.unwrap();
        let (c2, r2) = ctl_request(&info, "POST", "/open", Some(&body)).await.unwrap();
        assert_eq!((c1, c2), (200, 200));
        let p1 = serde_json::from_str::<serde_json::Value>(&r1).unwrap()["port"].as_u64().unwrap();
        let p2 = serde_json::from_str::<serde_json::Value>(&r2).unwrap()["port"].as_u64().unwrap();
        assert_eq!(p1, p2);
        assert_eq!(p1 as u16, preferred_port(peer));

        // Reload picks up updated allowlist count.
        let allow_peer = SecretKey::generate().public();
        std::fs::write(&cfg_path, format!("allow = [\"{allow_peer}\"]\n")).unwrap();
        let (code, _) = ctl_request(&info, "POST", "/reload", Some("{}")).await.unwrap();
        assert_eq!(code, 200);
        let (code, st) = ctl_request(&info, "GET", "/status", None).await.unwrap();
        assert_eq!(code, 200);
        assert_eq!(serde_json::from_str::<serde_json::Value>(&st).unwrap()["allow_count"], 1);

        // Close cancels listener and releases the loopback port immediately for rebind.
        let (code, r) = ctl_request(&info, "POST", "/close", Some(&body)).await.unwrap();
        assert_eq!(code, 200);
        assert_eq!(serde_json::from_str::<serde_json::Value>(&r).unwrap()["closed"], true);
        let (c_re, r_re) = ctl_request(&info, "POST", "/open", Some(&body)).await.unwrap();
        assert_eq!(c_re, 200);
        assert_eq!(serde_json::from_str::<serde_json::Value>(&r_re).unwrap()["port"].as_u64().unwrap(), p1);
        let (code, _) = ctl_request(&info, "POST", "/close", Some(&body)).await.unwrap();
        assert_eq!(code, 200);
        assert!(TcpListener::bind(("127.0.0.1", p1 as u16)).await.is_ok());

        // POST /shutdown stops the daemon cleanly.
        let (code, _) = ctl_request(&info, "POST", "/shutdown", Some("{}")).await.unwrap();
        assert_eq!(code, 200);
        let res = tokio::time::timeout(Duration::from_secs(5), handle).await.unwrap();
        assert!(res.unwrap().is_ok());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
