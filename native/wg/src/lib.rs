//! Single capture-thread ABI. One UDP worker per configured BoringTun peer.
//! The queues carry complete inner datagrams, never Windows adapter handles.
use base64::{engine::general_purpose::STANDARD, Engine};
use boringtun::{
    noise::{Tunn, TunnResult},
    x25519,
};
use ipnet::Ipv4Net;
use std::{
    net::{IpAddr, Ipv4Addr, ToSocketAddrs, UdpSocket},
    slice, str,
    sync::{
        atomic::{AtomicU8, Ordering::*},
        mpsc::{sync_channel, Receiver, SyncSender, TryRecvError},
        Arc,
    },
    thread,
    time::{Duration, Instant},
};

struct Profile {
    private: [u8; 32],
    public: [u8; 32],
    psk: Option<[u8; 32]>,
    keep: u16,
    address: Ipv4Addr,
    dns: Ipv4Addr,
    allowed: Vec<Ipv4Net>,
    endpoint: String,
    mtu: u16,
}
fn key(s: &str) -> Option<[u8; 32]> {
    let k: [u8; 32] = STANDARD.decode(s).ok()?.try_into().ok()?;
    (k != [0; 32]).then_some(k)
}
fn parse(text: &str) -> Option<Profile> {
    let (mut private, mut public, mut psk, mut address, mut dns, mut endpoint) =
        (None, None, None, None, None, None);
    let mut allowed = Vec::new();
    let (mut section, mut keep, mut mtu) = (0, 0, 1420);
    for raw in text.trim_start_matches('\u{feff}').lines() {
        let line = raw.split('#').next()?.trim();
        if line.is_empty() {
            continue;
        }
        match line.to_ascii_lowercase().as_str() {
            "[interface]" if section == 0 => {
                section = 1;
                continue;
            }
            "[peer]" if section == 1 => {
                section = 2;
                continue;
            }
            _ => (),
        }
        let (k, v) = line.split_once('=')?;
        let v = v.trim();
        match (section, k.trim().to_ascii_lowercase().as_str()) {
            (1, "privatekey") if private.is_none() => private = Some(key(v)?),
            (1, "address") => {
                for a in v.split(',') {
                    let a = a.trim();
                    let ip = if a.contains('/') {
                        a.parse::<ipnet::IpNet>().ok()?.addr()
                    } else {
                        a.parse().ok()?
                    };
                    if let IpAddr::V4(ip) = ip {
                        address.get_or_insert(ip);
                    }
                }
            }
            (1, "dns") => {
                for a in v.split(',') {
                    if let Ok(ip) = a.trim().parse::<Ipv4Addr>() {
                        dns.get_or_insert(ip);
                    }
                }
            }
            (1, "mtu") => mtu = v.parse().ok()?,
            (1, "listenport" | "table" | "fwmark") => (), // No system interface or routing table.
            (2, "publickey") if public.is_none() => public = Some(key(v)?),
            (2, "presharedkey") if psk.is_none() => psk = Some(key(v)?),
            (2, "persistentkeepalive") => {
                keep = if v.eq_ignore_ascii_case("off") {
                    0
                } else {
                    v.parse().ok()?
                }
            }
            (2, "endpoint") if endpoint.is_none() => {
                let (host, port) = v.rsplit_once(':')?;
                if port.parse::<u16>().ok()? == 0
                    || host.is_empty()
                    || host.len() > 253
                    || !(host
                        .bytes()
                        .all(|c| c.is_ascii_alphanumeric() || b".-".contains(&c))
                        || host
                            .strip_prefix('[')
                            .and_then(|h| h.strip_suffix(']'))
                            .is_some_and(|h| h.parse::<std::net::Ipv6Addr>().is_ok()))
                {
                    return None;
                }
                endpoint = Some(v.to_owned());
            }
            (2, "allowedips") => {
                for a in v.split(',') {
                    if let ipnet::IpNet::V4(net) = a.trim().parse().ok()? {
                        allowed.push(net)
                    }
                }
            }
            _ => return None,
        }
    }
    let dns = dns?;
    if !(576..=1500).contains(&mtu) || !allowed.iter().any(|n| n.contains(&dns)) {
        return None;
    }
    Some(Profile {
        private: private?,
        public: public?,
        psk,
        keep,
        address: address?,
        dns,
        allowed,
        endpoint: endpoint?,
        mtu,
    })
}
const READY: u8 = 2;
type Frame = Vec<u8>;
struct Peer {
    config: Frame,
    info: Frame,
    state: Arc<AtomicU8>,
    tx: SyncSender<Frame>,
    rx: Receiver<Frame>,
}
fn worker(p: Profile, state: Arc<AtomicU8>, rx: Receiver<Frame>, tx: SyncSender<Frame>) {
    // All hostname lookup and timer work stays off the capture thread.
    let mut attempt = 0;
    loop {
        match rx.try_recv() {
            Err(TryRecvError::Disconnected) => return,
            _ => (),
        }
        let addr = p.endpoint.to_socket_addrs().ok().and_then(|a| {
            let a: Vec<_> = a.collect();
            a.get(attempt % a.len().max(1)).copied()
        });
        attempt += 1;
        let Some(addr) = addr else {
            state.store(3, Release);
            thread::sleep(Duration::from_secs(5));
            continue;
        };
        let socket = UdpSocket::bind(if addr.is_ipv4() {
            "0.0.0.0:0"
        } else {
            "[::]:0"
        })
        .and_then(|s| {
            s.connect(addr)?;
            s.set_nonblocking(true)?;
            Ok(s)
        });
        let Ok(s) = socket else {
            state.store(4, Release);
            thread::sleep(Duration::from_secs(5));
            continue;
        };
        let mut t = Tunn::new(
            x25519::StaticSecret::from(p.private),
            x25519::PublicKey::from(p.public),
            p.psk,
            Some(p.keep),
            1,
            None,
        );
        let mut buf = vec![0; 65536];
        let mut out = vec![0; 65536 + 64];
        let start = Instant::now();
        let mut timer = start;
        let mut probe = start;
        if let TunnResult::WriteToNetwork(b) = t.format_handshake_initiation(&mut out, false) {
            let _ = s.send(b);
        }
        loop {
            let mut busy = false;
            for _ in 0..64 {
                match rx.try_recv() {
                    Ok(b) => {
                        busy = true;
                        if state.load(Acquire) == READY
                            && b.len() >= 20
                            && b.len() <= p.mtu as usize
                            && b[12..16] == p.address.octets()
                            && p.allowed
                                .iter()
                                .any(|n| n.contains(&Ipv4Addr::new(b[16], b[17], b[18], b[19])))
                        {
                            if let TunnResult::WriteToNetwork(data) = t.encapsulate(&b, &mut out) {
                                let _ = s.send(data);
                            }
                        }
                    }
                    Err(TryRecvError::Disconnected) => return,
                    Err(_) => break,
                }
            }
            for _ in 0..64 {
                let Ok(n) = s.recv(&mut buf) else { break };
                busy = true;
                let mut bytes = &buf[..n];
                loop {
                    match t.decapsulate(Some(addr.ip()), bytes, &mut out) {
                        TunnResult::WriteToNetwork(b) => {
                            let _ = s.send(b);
                            bytes = &[];
                        }
                        TunnResult::WriteToTunnelV4(b, src) => {
                            if b.len() >= 20
                                && b.len() <= p.mtu as usize
                                && b[16..20] == p.address.octets()
                                && p.allowed.iter().any(|n| n.contains(&src))
                            {
                                let _ = tx.try_send(b.to_vec());
                            }
                            break;
                        }
                        _ => break,
                    }
                }
            }
            if timer.elapsed() >= Duration::from_millis(100) {
                timer = Instant::now();
                if let TunnResult::WriteToNetwork(b) = t.update_timers(&mut out) {
                    let _ = s.send(b);
                }
                match t.time_since_last_handshake() {
                    Some(age) if age.as_secs() < 45 => {
                        state.store(READY, Release);
                        if age.as_secs() >= 30 && probe.elapsed().as_secs() >= 10 {
                            probe = timer;
                            if let TunnResult::WriteToNetwork(b) =
                                t.format_handshake_initiation(&mut out, false)
                            {
                                let _ = s.send(b);
                            }
                        }
                    }
                    None if start.elapsed().as_secs() < 15 => (),
                    _ => {
                        state.store(5, Release);
                        break;
                    }
                }
            }
            if !busy {
                thread::sleep(Duration::from_millis(1))
            }
        }
    }
}

// Opaque handles are owned exclusively by the Blood capture loop.
#[no_mangle]
unsafe extern "C" fn wg_config(
    slot: &mut usize,
    data: *const u8,
    n: usize,
    info: *mut u8,
    cap: usize,
) -> u32 {
    let bytes = if n == 0 {
        &[]
    } else {
        slice::from_raw_parts(data, n)
    };
    if *slot != 0 && (&*(*slot as *const Peer)).config != bytes {
        drop(Box::from_raw(*slot as *mut Peer));
        *slot = 0;
    }
    if *slot == 0 {
        if n == 0 || n > 65536 {
            return 0;
        }
        let Some(p) = str::from_utf8(bytes).ok().and_then(parse) else {
            return 0;
        };
        let mut meta = p.address.octets().to_vec();
        meta.extend(p.dns.octets());
        meta.extend(p.mtu.to_be_bytes());
        meta.extend(
            p.endpoint
                .rsplit_once(':')
                .unwrap()
                .0
                .trim_matches(['[', ']'])
                .as_bytes(),
        );
        let (tx, input) = sync_channel(256);
        let (output, rx) = sync_channel(256);
        let state = Arc::new(AtomicU8::new(1));
        let flag = state.clone();
        if thread::Builder::new()
            .spawn(move || worker(p, flag, input, output))
            .is_err()
        {
            return 4;
        }
        *slot = Box::into_raw(Box::new(Peer {
            config: bytes.to_vec(),
            state,
            tx,
            rx,
            info: meta,
        })) as usize;
    }
    let peer = &*(*slot as *const Peer);
    if cap < peer.info.len() {
        return 0;
    }
    std::ptr::copy_nonoverlapping(peer.info.as_ptr(), info, peer.info.len());
    (peer.info.len() as u32) * 256 + peer.state.load(Acquire) as u32
}
#[no_mangle]
unsafe extern "C" fn wg_packet(slot: usize, data: *mut u8, n: usize, send: i32) -> u32 {
    if slot == 0 {
        return 0;
    }
    let peer = &*(slot as *const Peer);
    if peer.state.load(Acquire) != READY {
        return 0;
    }
    if send != 0 {
        return peer
            .tx
            .try_send(slice::from_raw_parts(data, n).to_vec())
            .is_ok() as u32;
    }
    if let Ok(b) = peer.rx.try_recv() {
        if b.len() <= n {
            std::ptr::copy_nonoverlapping(b.as_ptr(), data, b.len());
            return b.len() as u32;
        }
    }
    0
}

#[cfg(test)]
mod tests;
