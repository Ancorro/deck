use std::collections::HashMap;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};
use deck_tunnel::{
    Client, DaemonOptions, IrohConfig, VERSION, ctl_request, dial_via_daemon, load_key,
    pipe_stdio, read_ctl, resolve_peer, run_daemon, serve,
};
use tokio::io::AsyncWriteExt;
use tokio_util::sync::CancellationToken;

fn home_dir() -> Result<PathBuf> {
    std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map(PathBuf::from)
        .context("HOME or USERPROFILE not set")
}

fn expand_home(raw: &str, home: &Path) -> PathBuf {
    if raw == "~" {
        return home.to_path_buf();
    }
    if let Some(rest) = raw.strip_prefix("~/").or_else(|| raw.strip_prefix("~\\")) {
        return home.join(rest);
    }
    PathBuf::from(raw)
}

fn strip_quotes(val: &str) -> &str {
    if val.len() >= 2
        && ((val.starts_with('"') && val.ends_with('"'))
            || (val.starts_with('\'') && val.ends_with('\'')))
    {
        return &val[1..val.len() - 1];
    }
    val
}

fn load_deck_env_file(path: &Path) -> HashMap<String, String> {
    let mut map = HashMap::new();
    let Ok(text) = std::fs::read_to_string(path) else {
        return map;
    };
    for raw_line in text.lines() {
        let mut line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some(rest) = line.strip_prefix("export ") {
            line = rest.trim_start();
        }
        let Some((k, v)) = line.split_once('=') else {
            continue;
        };
        let key = k.trim();
        if !key.is_empty() {
            map.insert(key.to_string(), strip_quotes(v.trim()).to_string());
        }
    }
    map
}

fn deck_env_value(key: &str, file_env: &HashMap<String, String>) -> Option<String> {
    if let Some(v) = std::env::var_os(key).filter(|v| !v.is_empty()) {
        return Some(v.to_string_lossy().into_owned());
    }
    file_env.get(key).filter(|v| !v.is_empty()).cloned()
}

fn default_config_dir() -> Result<PathBuf> {
    let home = home_dir()?;
    if let Some(d) = std::env::var_os("DECK_DATA").filter(|v| !v.is_empty()) {
        return Ok(expand_home(&d.to_string_lossy(), &home));
    }
    let default_dir = home.join(".config/deck");
    let file_env = load_deck_env_file(&default_dir.join("env"));
    if let Some(d) = file_env.get("DECK_DATA").filter(|v| !v.is_empty()) {
        return Ok(expand_home(d, &home));
    }
    Ok(default_dir)
}

fn default_target(config: &Path) -> String {
    let file_env = load_deck_env_file(&config.join("env"));
    if let Some(tp) = deck_env_value("DECK_TUNNEL_PORT", &file_env)
        .and_then(|v| v.parse::<u16>().ok())
        .filter(|&p| p > 0)
    {
        return format!("127.0.0.1:{tp}");
    }
    if let Some(p) = deck_env_value("DECK_PORT", &file_env)
        .and_then(|v| v.parse::<u16>().ok())
        .filter(|&p| p > 0 && p < u16::MAX)
    {
        return format!("127.0.0.1:{}", p + 1);
    }
    "127.0.0.1:8788".into()
}

fn default_inventory(config: &Path) -> Option<PathBuf> {
    let home = home_dir().ok()?;
    let file_env = load_deck_env_file(&config.join("env"));
    if let Some(inv) = deck_env_value("DECK_INVENTORY", &file_env) {
        return Some(expand_home(&inv, &home));
    }
    if let Some(notes) = deck_env_value("DECK_NOTES", &file_env) {
        let p = expand_home(&notes, &home).join("inventory.toml");
        if p.is_file() {
            return Some(p);
        }
    }
    let fallback = home.join("deck-notes/inventory.toml");
    fallback.is_file().then_some(fallback)
}

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let opt = |name: &str| {
        args.iter()
            .position(|a| a == name)
            .and_then(|i| args.get(i + 1))
            .cloned()
    };
    match args.first().map(String::as_str) {
        Some("--version") | Some("-V") | Some("version") => {
            println!("deck-iroh {VERSION}");
            Ok(())
        }
        Some("daemon") => {
            let config = default_config_dir()?;
            let shutdown = CancellationToken::new();
            let sig_cancel = shutdown.clone();
            tokio::spawn(async move {
                #[cfg(unix)]
                {
                    use tokio::signal::unix::{SignalKind, signal};
                    if let Ok(mut term) = signal(SignalKind::terminate()) {
                        tokio::select! {
                            _ = tokio::signal::ctrl_c() => {}
                            _ = term.recv() => {}
                        }
                    } else {
                        let _ = tokio::signal::ctrl_c().await;
                    }
                }
                #[cfg(not(unix))]
                {
                    let _ = tokio::signal::ctrl_c().await;
                }
                sig_cancel.cancel();
            });
            let opts = DaemonOptions {
                key_path: opt("--key")
                    .map(PathBuf::from)
                    .unwrap_or_else(|| config.join("iroh.key")),
                target: opt("--to")
                    .unwrap_or_else(|| default_target(&config))
                    .parse()?,
                id_file: opt("--id-file")
                    .map(PathBuf::from)
                    .unwrap_or_else(|| config.join("iroh.id")),
                config_path: opt("--config")
                    .map(PathBuf::from)
                    .unwrap_or_else(|| config.join("iroh.toml")),
                ctl_file: opt("--ctl-file")
                    .map(PathBuf::from)
                    .unwrap_or_else(|| config.join("iroh-ctl.json")),
                inventory_path: opt("--inventory")
                    .map(PathBuf::from)
                    .or_else(|| default_inventory(&config)),
                relay_mode: None,
                shutdown,
            };
            run_daemon(opts, |info| {
                println!("{}", info.id);
            })
            .await
        }
        Some("serve") => {
            let config = default_config_dir()?;
            let key = load_key(
                &opt("--key")
                    .map(PathBuf::from)
                    .unwrap_or_else(|| config.join("iroh.key")),
            )?;
            let to = opt("--to")
                .unwrap_or_else(|| default_target(&config))
                .parse()?;
            let id_file = opt("--id-file")
                .map(PathBuf::from)
                .unwrap_or_else(|| config.join("iroh.id"));
            serve(key, to, |id| {
                println!("{id}");
                let _ = deck_tunnel::write_private_atomic(&id_file, &format!("{id}\n"));
            })
            .await
        }
        Some("connect") => {
            let host = args.get(1).context("connect HOSTKEY")?.parse()?;
            let port = Client::new().await?.open(host).await?;
            println!("http://127.0.0.1:{port}/");
            std::future::pending().await
        }
        Some("dial") => {
            let config = default_config_dir()?;
            let target_arg = args.get(1).context("dial HOST_OR_KEY SERVICE")?;
            let service = args.get(2).context("dial HOST_OR_KEY SERVICE")?;
            let cfg_path = opt("--config")
                .map(PathBuf::from)
                .unwrap_or_else(|| config.join("iroh.toml"));
            let inv_path = opt("--inventory")
                .map(PathBuf::from)
                .or_else(|| default_inventory(&config));
            let cfg = IrohConfig::load(&cfg_path).unwrap_or_default();
            let host = resolve_peer(target_arg, &cfg, inv_path.as_deref())?;
            let ctl_path = opt("--ctl-file")
                .map(PathBuf::from)
                .unwrap_or_else(|| config.join("iroh-ctl.json"));
            if let Ok(ctl) = read_ctl(&ctl_path) {
                match dial_via_daemon(&ctl, host, service).await {
                    Ok((tcp, leftover)) => {
                        let (mut rd, mut wr) = tcp.into_split();
                        let mut stdout = tokio::io::stdout();
                        if !leftover.is_empty() {
                            stdout.write_all(&leftover).await?;
                            stdout.flush().await?;
                        }
                        let mut stdin = tokio::io::stdin();
                        let mut up = std::pin::pin!(async {
                            let r = tokio::io::copy(&mut stdin, &mut wr).await;
                            let _ = wr.shutdown().await;
                            r
                        });
                        let mut down = std::pin::pin!(async {
                            let r = tokio::io::copy(&mut rd, &mut stdout).await;
                            let _ = stdout.flush().await;
                            r
                        });
                        tokio::select! {
                            _ = &mut down => {}
                            _ = &mut up => {
                                let _ = down.await;
                            }
                        }
                        return Ok(());
                    }
                    Err((true, e)) => return Err(e),
                    Err((false, _)) => {}
                }
            }
            let key_path = opt("--key")
                .map(PathBuf::from)
                .unwrap_or_else(|| config.join("iroh.key"));
            let client = Client::with_key(load_key(&key_path)?).await?;
            let (send, recv) = client.open_service_stream(host, service).await?;
            pipe_stdio(send, recv).await;
            client.endpoint().close().await;
            Ok(())
        }
        Some("status") => {
            let config = default_config_dir()?;
            let ctl_path = opt("--ctl-file")
                .map(PathBuf::from)
                .unwrap_or_else(|| config.join("iroh-ctl.json"));
            let ctl = read_ctl(&ctl_path)?;
            let (code, body) = ctl_request(&ctl, "GET", "/status", None).await?;
            println!("{body}");
            if code != 200 {
                bail!("status returned HTTP {code}");
            }
            Ok(())
        }
        Some("reload") => {
            let config = default_config_dir()?;
            let ctl_path = opt("--ctl-file")
                .map(PathBuf::from)
                .unwrap_or_else(|| config.join("iroh-ctl.json"));
            let ctl = read_ctl(&ctl_path)?;
            let (code, body) = ctl_request(&ctl, "POST", "/reload", Some("{}")).await?;
            println!("{body}");
            if code != 200 {
                bail!("reload returned HTTP {code}");
            }
            Ok(())
        }
        _ => bail!(
            "usage: deck-iroh --version | daemon [--key FILE] [--to ADDR] [--id-file FILE] [--config FILE] [--ctl-file FILE] | serve [--key FILE] [--to ADDR] [--id-file FILE] | connect HOSTKEY | dial HOST_OR_KEY SERVICE [--key FILE] [--ctl-file FILE] [--inventory FILE] | status | reload"
        ),
    }
}
