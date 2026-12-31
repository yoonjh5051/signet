//! 계정 비밀번호의 scrypt 기록 (서버 0.13, 명세 6.14).
//!
//! 계정 만들기와 남의 비밀번호 재설정은 서명한 승인에 비밀번호 해시의 앞 16자를 묶는다.
//! 그래서 해시를 서버가 아니라 앱이 계산해 `pw` 로 보낸다. 서버(`accounts._derive`)와 같은 식이다:
//! 비밀번호를 NFC 로 정규화한 UTF-8, 소금은 16진을 푼 16바이트, `n=32768 r=8 p=1`, 결과 32바이트.
//!
//! PBKDF2-HMAC-SHA256 은 운영체제(Windows 는 CNG, macOS 는 CommonCrypto)에 맡기고,
//! 여기서는 scrypt 의 메모리 단계(Salsa20/8, BlockMix, ROMix, RFC 7914)만 한다.

use serde::Serialize;

/// 서버의 `accounts.SCRYPT` 와 같은 값.
pub const N: u32 = 32768;
pub const R: u32 = 8;
pub const P: u32 = 1;
/// 서버가 받는 가장 짧은 비밀번호 (글자 수).
pub const MIN_CHARS: usize = 10;

/// `POST /manage/accounts` 의 `pw`.
#[derive(Serialize, Clone, Debug)]
pub struct PwRecord {
    pub salt: String,
    pub hash: String,
    pub n: u32,
    pub r: u32,
    pub p: u32,
}

impl PwRecord {
    /// 승인 `target` 에 넣는 해시 앞 16자.
    pub fn hash_prefix(&self) -> &str {
        &self.hash[..16]
    }
}

/// 새 소금으로 비밀번호의 기록을 만든다. 32MB 를 쓰고 릴리스 빌드에서 0.1초쯤 걸린다.
pub fn hash_password(password: &str) -> Result<PwRecord, String> {
    let salt_hex = crate::util::random_hex(16);
    let salt: Vec<u8> = (0..16).map(|i| u8::from_str_radix(&salt_hex[i * 2..i * 2 + 2], 16).unwrap_or(0)).collect();
    let mut pw = nfc(password)?;
    let mut out = [0u8; 32];
    let r = scrypt(pw.as_bytes(), &salt, N, R, P, &mut out);
    crate::util::wipe_string(&mut pw);
    r?;
    Ok(PwRecord { salt: salt_hex, hash: hex(&out), n: N, r: R, p: P })
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

/// 유니코드 NFC 정규화 (Windows `NormalizeString`).
#[cfg(windows)]
pub fn nfc(s: &str) -> Result<String, String> {
    use windows::Win32::Globalization::{NormalizeString, NormalizationC};
    if s.is_empty() {
        return Ok(String::new());
    }
    let src: Vec<u16> = s.encode_utf16().collect();
    // 처음 부르면 필요한 길이의 추정값이 온다. 부족하면 그 값으로 다시 부른다.
    let mut cap = unsafe { NormalizeString(NormalizationC, &src, None) };
    for _ in 0..4 {
        if cap <= 0 {
            break;
        }
        let mut dst = vec![0u16; cap as usize];
        let n = unsafe { NormalizeString(NormalizationC, &src, Some(&mut dst)) };
        if n > 0 {
            dst.truncate(n as usize);
            return String::from_utf16(&dst).map_err(|e| e.to_string());
        }
        cap = -n;
    }
    Err("비밀번호를 정규화하지 못했습니다".into())
}

/// 유니코드 NFC 정규화 (Foundation).
#[cfg(target_os = "macos")]
pub fn nfc(s: &str) -> Result<String, String> {
    Ok(objc2_foundation::NSString::from_str(s).precomposedStringWithCanonicalMapping().to_string())
}

#[cfg(windows)]
fn pbkdf2_sha256(password: &[u8], salt: &[u8], out: &mut [u8]) -> Result<(), String> {
    use windows::Win32::Security::Cryptography::{BCryptDeriveKeyPBKDF2, BCRYPT_HMAC_SHA256_ALG_HANDLE};
    let st = unsafe { BCryptDeriveKeyPBKDF2(BCRYPT_HMAC_SHA256_ALG_HANDLE, Some(password), Some(salt), 1, out, 0) };
    if st.is_ok() {
        Ok(())
    } else {
        Err(format!("PBKDF2 계산에 실패했습니다 (0x{:08X})", st.0 as u32))
    }
}

#[cfg(target_os = "macos")]
fn pbkdf2_sha256(password: &[u8], salt: &[u8], out: &mut [u8]) -> Result<(), String> {
    use std::ffi::{c_char, c_int};
    // CommonCrypto (libSystem 에 들어 있다). <CommonCrypto/CommonKeyDerivation.h>
    extern "C" {
        fn CCKeyDerivationPBKDF(
            algorithm: u32,
            password: *const c_char,
            password_len: usize,
            salt: *const u8,
            salt_len: usize,
            prf: u32,
            rounds: u32,
            derived: *mut u8,
            derived_len: usize,
        ) -> c_int;
    }
    const PBKDF2: u32 = 2;
    const HMAC_SHA256: u32 = 3;
    let st = unsafe { CCKeyDerivationPBKDF(PBKDF2, password.as_ptr().cast(), password.len(), salt.as_ptr(), salt.len(), HMAC_SHA256, 1, out.as_mut_ptr(), out.len()) };
    if st == 0 {
        Ok(())
    } else {
        Err(format!("PBKDF2 계산에 실패했습니다 ({st})"))
    }
}

/// scrypt (RFC 7914). `n` 은 2 의 거듭제곱이어야 한다.
pub fn scrypt(password: &[u8], salt: &[u8], n: u32, r: u32, p: u32, out: &mut [u8]) -> Result<(), String> {
    if n < 2 || !n.is_power_of_two() || r == 0 || p == 0 {
        return Err("scrypt 매개변수가 올바르지 않습니다".into());
    }
    let block = 128 * r as usize;
    let mut b = vec![0u8; block * p as usize];
    pbkdf2_sha256(password, salt, &mut b)?;
    let mut v = vec![0u32; 32 * r as usize * n as usize];
    let mut x = vec![0u32; 32 * r as usize];
    let mut y = vec![0u32; 32 * r as usize];
    for chunk in b.chunks_mut(block) {
        romix(chunk, n as usize, r as usize, &mut v, &mut x, &mut y);
    }
    let result = pbkdf2_sha256(password, &b, out);
    b.iter_mut().for_each(|z| *z = 0);
    v.iter_mut().for_each(|z| *z = 0);
    result
}

fn romix(b: &mut [u8], n: usize, r: usize, v: &mut [u32], x: &mut [u32], y: &mut [u32]) {
    let words = 32 * r;
    for (w, c) in x.iter_mut().zip(b.as_chunks::<4>().0) {
        *w = u32::from_le_bytes(*c);
    }
    for i in 0..n {
        v[i * words..(i + 1) * words].copy_from_slice(x);
        blockmix(x, y, r);
    }
    for _ in 0..n {
        let j = x[words - 16] as usize & (n - 1);
        for (a, b) in x.iter_mut().zip(&v[j * words..(j + 1) * words]) {
            *a ^= *b;
        }
        blockmix(x, y, r);
    }
    for (c, w) in b.as_chunks_mut::<4>().0.iter_mut().zip(x.iter()) {
        *c = w.to_le_bytes();
    }
}

/// BlockMix: `b` 를 제자리에서 바꾼다. `tmp` 는 같은 크기의 작업 칸.
fn blockmix(b: &mut [u32], tmp: &mut [u32], r: usize) {
    let mut t = [0u32; 16];
    t.copy_from_slice(&b[(2 * r - 1) * 16..2 * r * 16]);
    for i in 0..2 * r {
        for (a, c) in t.iter_mut().zip(&b[i * 16..(i + 1) * 16]) {
            *a ^= *c;
        }
        salsa20_8(&mut t);
        // 짝수 번째는 앞 절반에, 홀수 번째는 뒤 절반에.
        let dst = (i / 2 + (i % 2) * r) * 16;
        tmp[dst..dst + 16].copy_from_slice(&t);
    }
    b.copy_from_slice(tmp);
}

fn salsa20_8(b: &mut [u32; 16]) {
    let mut x = *b;
    for _ in 0..4 {
        macro_rules! qr {
            ($a:expr, $b:expr, $c:expr, $d:expr) => {
                x[$b] ^= x[$a].wrapping_add(x[$d]).rotate_left(7);
                x[$c] ^= x[$b].wrapping_add(x[$a]).rotate_left(9);
                x[$d] ^= x[$c].wrapping_add(x[$b]).rotate_left(13);
                x[$a] ^= x[$d].wrapping_add(x[$c]).rotate_left(18);
            };
        }
        qr!(0, 4, 8, 12);
        qr!(5, 9, 13, 1);
        qr!(10, 14, 2, 6);
        qr!(15, 3, 7, 11);
        qr!(0, 1, 2, 3);
        qr!(5, 6, 7, 4);
        qr!(10, 11, 8, 9);
        qr!(15, 12, 13, 14);
    }
    for (a, c) in b.iter_mut().zip(x.iter()) {
        *a = a.wrapping_add(*c);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(pw: &[u8], salt: &[u8], n: u32, r: u32, p: u32, len: usize) -> String {
        let mut out = vec![0u8; len];
        scrypt(pw, salt, n, r, p, &mut out).unwrap();
        hex(&out)
    }

    #[test]
    fn pbkdf2_vector() {
        let mut out = [0u8; 64];
        pbkdf2_sha256(b"passwd", b"salt", &mut out).unwrap();
        assert_eq!(hex(&out), "55ac046e56e3089fec1691c22544b605f94185216dde0465e68b9d57c20dacbc49ca9cccf179b645991664b39d77ef317c71b845b1e30bd509112041d3a19783");
    }

    #[test]
    fn rfc7914_vectors() {
        assert_eq!(
            run(b"", b"", 16, 1, 1, 64),
            "77d6576238657b203b19ca42c18a0497f16b4844e3074ae8dfdffa3fede21442fcd0069ded0948f8326a753a0fc81f17e8d3e0fb2e0d3628cf35e20c38d18906"
        );
        assert_eq!(
            run(b"password", b"NaCl", 1024, 8, 16, 64),
            "fdbabe1c9d3472007856e7190d01e9fe7c6ad7cbc8237830e77376634b3731622eaf30d92e22a3886ff109279d9830dac727afb94a83ee6d8360cbdfa2cc0640"
        );
    }

    /// 서버(`hashlib.scrypt`)와 같은 값이 나오는지: 풀어 쓴 한글(자모)을 NFC 로 모은 뒤 서버의 매개변수로.
    #[test]
    fn matches_server_parameters() {
        let pw = nfc("\u{1100}\u{1161}\u{11a8} password1").unwrap();
        assert_eq!(pw.as_bytes(), b"\xea\xb0\x81 password1");
        let salt = [0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88, 0x99, 0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff];
        assert_eq!(run(pw.as_bytes(), &salt, N, R, P, 32), "e2533c0a457f57c69f7b06419315fd23a9360b6705e2197e57dd02a7c04df2f4");
    }

    #[test]
    fn record_shape() {
        let rec = hash_password("0123456789").unwrap();
        assert_eq!(rec.salt.len(), 32);
        assert_eq!(rec.hash.len(), 64);
        assert_eq!(rec.hash_prefix().len(), 16);
        assert_eq!((rec.n, rec.r, rec.p), (N, R, P));
        assert_ne!(hash_password("0123456789").unwrap().hash, rec.hash, "소금은 매번 새로 만든다");
    }
}
