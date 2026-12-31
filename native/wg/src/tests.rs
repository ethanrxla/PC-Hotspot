use super::*;

#[test]
fn profile_validation() {
    // Construct parser fixtures only in memory.
    let k = STANDARD.encode([11; 32]);
    let text=format!("[Interface]\nPrivateKey = {k}\nAddress = 192.0.2.2/32, 2001:db8::2/128\nDNS=192.0.2.1\nMTU = 1300\n[Peer]\nPublicKey = {k}\nAllowedIPs = 192.0.2.0/24, ::/0\nEndpoint = vpn.example:12345 # host\nPersistentKeepalive=25");
    let p = parse(&text).unwrap();
    assert_eq!((p.keep, p.mtu), (25, 1300));
    assert!(parse(&text.replace("vpn.example", "[2001:db8::1]")).is_some());
    for bad in [
        text.replace("/24", "/32"),
        text.replace("1300", "0"),
        text.replace("12345", "99999"),
        text.replace(&k, "invalid"),
        format!("{text}\n[Peer]"),
    ] {
        assert!(parse(&bad).is_none());
    }
}

#[test]
#[ignore = "requires a disposable echo peer and WG_ECHO_CONFIG"]
fn echo_peer() {
    let config = std::fs::read(std::env::var("WG_ECHO_CONFIG").unwrap()).unwrap();
    let mut slot = 0;
    let mut info = [0u8; 264];
    unsafe {
        let status = |slot: &mut usize, info: &mut [u8]| {
            wg_config(
                slot,
                config.as_ptr(),
                config.len(),
                info.as_mut_ptr(),
                info.len(),
            ) & 255
        };
        assert_eq!(status(&mut slot, &mut info), 1);
        for _ in 0..150 {
            thread::sleep(Duration::from_millis(100));
            if status(&mut slot, &mut info) == 2 {
                break;
            }
        }
        assert_eq!(status(&mut slot, &mut info), 2);
        println!("authenticated handshake with PSK");
        let mut data = [
            0x45, 0, 0, 32, 0, 0, 0, 0, 64, 17, 0, 0, 192, 0, 2, 2, 192, 0, 2, 1, 0x40, 0, 0, 53,
            0, 12, 0, 0, 1, 2, 3, 4,
        ];
        let mut buf = [0; 1500];
        for allowed in [false, true] {
            data[16] = if allowed { 192 } else { 198 };
            assert_eq!(wg_packet(slot, data.as_mut_ptr(), data.len(), 1), 1);
            let mut n = 0;
            for _ in 0..100 {
                thread::sleep(Duration::from_millis(10));
                n = wg_packet(slot, buf.as_mut_ptr(), buf.len(), 0);
                if n != 0 {
                    break;
                }
            }
            if !allowed {
                assert_eq!(n, 0);
                continue;
            }
            assert_eq!(n, 32);
            assert_eq!(&buf[12..16], &data[16..20]);
            assert_eq!(&buf[28..32], &data[28..]);
            println!("AllowedIPs denied outside prefix; inner IPv4 UDP echo matched");
        }
        assert_eq!(
            wg_config(&mut slot, config.as_ptr(), 0, info.as_mut_ptr(), info.len()),
            0
        );
        assert_eq!(slot, 0);
    }
}
