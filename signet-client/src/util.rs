//! 작은 도구들: 문자열 변환, 비밀 값 보관, 시각, 난수.

use std::process::{Command, Output, Stdio};
use std::time::{SystemTime, UNIX_EPOCH};

/// 운영체제마다 다른 것: 난수, 시간대, 창 없이 띄우기.
#[cfg(windows)]
mod sys {
    use std::os::windows::process::CommandExt;
    use std::process::Command;

    use windows::Win32::Security::Cryptography::{BCryptGenRandom, BCRYPT_USE_SYSTEM_PREFERRED_RNG};
    use windows::Win32::System::Time::{GetTimeZoneInformation, TIME_ZONE_INFORMATION};

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    pub fn random(buf: &mut [u8]) -> bool {
        unsafe { BCryptGenRandom(None, buf, BCRYPT_USE_SYSTEM_PREFERRED_RNG) }.is_ok()
    }

    pub fn offset_secs(_t: i64) -> i64 {
        let mut tz = TIME_ZONE_INFORMATION::default();
        let r = unsafe { GetTimeZoneInformation(&mut tz) };
        let mut bias = tz.Bias as i64;
        if r == 2 {
            bias += tz.DaylightBias as i64;
        } else if r == 1 {
            bias += tz.StandardBias as i64;
        }
        -bias * 60
    }

    pub fn hide(cmd: &mut Command) -> &mut Command {
        cmd.creation_flags(CREATE_NO_WINDOW)
    }
}

#[cfg(unix)]
mod sys {
    use std::process::Command;

    pub fn random(buf: &mut [u8]) -> bool {
        // getentropy 는 한 번에 256바이트까지 준다.
        buf.chunks_mut(256).all(|c| unsafe { libc::getentropy(c.as_mut_ptr().cast(), c.len()) } == 0)
    }

    /// 그 시각의 시간대 차이 (서머타임 포함).
    pub fn offset_secs(t: i64) -> i64 {
        let mut tm: libc::tm = unsafe { std::mem::zeroed() };
        if unsafe { libc::localtime_r(&t, &mut tm) }.is_null() {
            return 0;
        }
        tm.tm_gmtoff
    }

    /// 콘솔 창이라는 것이 없다.
    pub fn hide(cmd: &mut Command) -> &mut Command {
        cmd
    }
}

/// Win32 에 넘길 NUL 종료 UTF-16 문자열.
#[cfg(windows)]
pub fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

#[cfg(windows)]
pub fn from_wide(buf: &[u16]) -> String {
    let n = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..n])
}

fn wipe_bytes(b: &mut [u8]) {
    for x in b.iter_mut() {
        // 최적화로 지워지지 않게 volatile 로 쓴다.
        unsafe { std::ptr::write_volatile(x, 0) };
    }
}

pub fn wipe_string(s: &mut String) {
    unsafe { wipe_bytes(s.as_bytes_mut()) };
    s.clear();
}

#[cfg(windows)]
pub fn wipe_wide(b: &mut [u16]) {
    for x in b.iter_mut() {
        unsafe { std::ptr::write_volatile(x, 0) };
    }
}

/// 메모리에만 두는 비밀 값(키 암호 등). 버려질 때 0 으로 덮는다.
pub struct Secret(Vec<u8>);

impl Secret {
    pub fn new(s: String) -> Self {
        Secret(s.into_bytes())
    }
    pub fn expose(&self) -> &str {
        std::str::from_utf8(&self.0).unwrap_or("")
    }
    pub fn duplicate(&self) -> Secret {
        Secret(self.0.clone())
    }
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
}

impl Drop for Secret {
    fn drop(&mut self) {
        wipe_bytes(&mut self.0);
    }
}

/// 운영체제 난수로 만든 16진 문자열.
pub fn random_hex(nbytes: usize) -> String {
    let mut buf = vec![0u8; nbytes];
    assert!(sys::random(&mut buf), "운영체제 난수를 얻지 못했습니다");
    buf.iter().map(|b| format!("{b:02x}")).collect()
}

pub fn now_unix() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0)
}

fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

fn civil_from_days(z: i64) -> (i64, i64, i64) {
    let z = z + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (if m <= 2 { yoe + era * 400 + 1 } else { yoe + era * 400 }, m, d)
}

/// `2026-12-19T06:22:15Z` → 유닉스 초.
pub fn parse_utc(s: &str) -> Option<i64> {
    let b = s.as_bytes();
    if b.len() < 19 || b[4] != b'-' || b[7] != b'-' || b[10] != b'T' || b[13] != b':' || b[16] != b':' {
        return None;
    }
    let n = |a: usize, z: usize| s.get(a..z)?.parse::<i64>().ok();
    let (y, mo, d, h, mi, se) = (n(0, 4)?, n(5, 7)?, n(8, 10)?, n(11, 13)?, n(14, 16)?, n(17, 19)?);
    Some(days_from_civil(y, mo, d) * 86400 + h * 3600 + mi * 60 + se)
}

pub fn iso_utc(t: i64) -> String {
    let (y, m, d) = civil_from_days(t.div_euclid(86400));
    let r = t.rem_euclid(86400);
    format!("{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}Z", r / 3600, r % 3600 / 60, r % 60)
}

/// 이 PC 의 시간대로 `2026-12-19 15:22`.
pub fn fmt_local(t: i64) -> String {
    let t = t + sys::offset_secs(t);
    let (y, m, d) = civil_from_days(t.div_euclid(86400));
    let r = t.rem_euclid(86400);
    format!("{y:04}-{m:02}-{d:02} {:02}:{:02}", r / 3600, r % 3600 / 60)
}

/// 문자열 시각을 이 PC 시간대로. 읽지 못하면 원문 그대로.
pub fn fmt_local_str(s: &str) -> String {
    parse_utc(s).map(fmt_local).unwrap_or_else(|| s.to_string())
}

pub fn fmt_relative(t: i64, now: i64) -> String {
    let d = now - t;
    if d < 0 {
        let f = -d;
        return if f < 3600 {
            format!("{}분 뒤", (f / 60).max(1))
        } else if f < 86400 {
            format!("{}시간 뒤", f / 3600)
        } else {
            format!("{}일 뒤", f / 86400)
        };
    }
    if d < 60 {
        "방금".into()
    } else if d < 3600 {
        format!("{}분 전", d / 60)
    } else if d < 86400 {
        format!("{}시간 전", d / 3600)
    } else {
        format!("{}일 전", d / 86400)
    }
}

pub fn fmt_relative_str(s: &str) -> String {
    parse_utc(s).map(|t| fmt_relative(t, now_unix())).unwrap_or_else(|| s.to_string())
}

/// 커밋 해시의 앞 7자.
pub fn short_hash(s: &str) -> &str {
    s.get(..7).unwrap_or(s)
}

/// 창을 띄우지 않고 실행해 출력을 모은다.
pub fn run_hidden(cmd: &mut Command) -> std::io::Result<Output> {
    sys::hide(cmd.stdin(Stdio::null())).output()
}

/// 창을 띄우지 않고 실행하되 표준 입력으로 내용을 넣는다.
pub fn run_hidden_with_input(cmd: &mut Command, input: &[u8]) -> std::io::Result<Output> {
    use std::io::Write;
    let mut child = sys::hide(cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped())).spawn()?;
    if let Some(mut si) = child.stdin.take() {
        si.write_all(input)?;
    }
    child.wait_with_output()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn utc_roundtrip() {
        let t = parse_utc("2026-12-19T06:22:15Z").unwrap();
        assert_eq!(iso_utc(t), "2026-12-19T06:22:15Z");
        assert_eq!(parse_utc("1970-01-01T00:00:00Z"), Some(0));
        assert_eq!(parse_utc("2000-03-01T00:00:00Z"), Some(951868800));
        assert!(parse_utc("어제").is_none());
    }

    #[test]
    fn relative() {
        assert_eq!(fmt_relative(100, 130), "방금");
        assert_eq!(fmt_relative(0, 600), "10분 전");
        assert_eq!(fmt_relative(0, 7200), "2시간 전");
        assert_eq!(fmt_relative(0, 3 * 86400), "3일 전");
        assert_eq!(fmt_relative(86400 * 80, 0), "80일 뒤");
    }

    #[test]
    fn secret_and_random() {
        let s = Secret::new("암호 abc".to_string());
        assert_eq!(s.expose(), "암호 abc");
        assert_eq!(s.duplicate().expose(), "암호 abc");
        let a = random_hex(16);
        assert_eq!(a.len(), 32);
        assert_ne!(a, random_hex(16));
    }
}
