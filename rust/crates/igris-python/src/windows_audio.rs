//! In-process Windows Core Audio playback check for notification speech.

use std::ffi::c_void;
use std::ptr::{null_mut, NonNull};
use std::thread;
use std::time::Duration;

#[repr(C)]
struct Guid(u32, u16, u16, [u8; 8]);

const DEVICE_ENUMERATOR: Guid = Guid(
    0xbcde0395,
    0xe52f,
    0x467c,
    [0x8e, 0x3d, 0xc4, 0x57, 0x92, 0x91, 0x69, 0x2e],
);
const DEVICE_ENUMERATOR_IID: Guid = Guid(
    0xa95664d2,
    0x9614,
    0x4f35,
    [0xa7, 0x46, 0xde, 0x8d, 0xb6, 0x36, 0x17, 0xe6],
);
const SESSION_MANAGER_IID: Guid = Guid(
    0x77aa99a0,
    0x1bd6,
    0x484f,
    [0x8b, 0xc7, 0x2c, 0x65, 0x4c, 0x9a, 0x9b, 0x6f],
);
const AUDIO_METER_IID: Guid = Guid(
    0xc02216f6,
    0x8c67,
    0x4b5b,
    [0x9d, 0x00, 0xd0, 0x08, 0xe7, 0x3e, 0x00, 0x64],
);
const CLSCTX_ALL: u32 = 23;
const RPC_E_CHANGED_MODE: i32 = 0x80010106_u32 as i32;
// 5 samples spaced 110 ms apart cover a 440 ms confirmation window when a
// session reports AudioSessionStateActive. Zero active sessions return immediately.
const ACTIVE_SILENCE_SAMPLES: usize = 5;
const ACTIVE_SAMPLE_INTERVAL: Duration = Duration::from_millis(110);
// WASAPI reports a 1-LSB float mixer floor (~2^-32 = 2.33e-10) when idle.
// 1e-6 (-120 dBFS) ignores mixer quantization while treating quiet real audio as busy.
const SILENCE_PEAK_EPSILON: f32 = 1e-6;

#[link(name = "ole32")]
extern "system" {
    fn CoInitializeEx(reserved: *mut c_void, options: u32) -> i32;
    fn CoUninitialize();
    fn CoCreateInstance(
        class: *const Guid,
        outer: *mut c_void,
        clsctx: u32,
        iid: *const Guid,
        out: *mut *mut c_void,
    ) -> i32;
}

#[link(name = "kernel32")]
extern "system" {
    fn GetCurrentProcessId() -> u32;
    fn ProcessIdToSessionId(process_id: u32, session_id: *mut u32) -> i32;
    fn WTSGetActiveConsoleSessionId() -> u32;
}

struct Apartment(bool);

impl Drop for Apartment {
    fn drop(&mut self) {
        if self.0 {
            // A successful CoInitializeEx must be balanced on the same thread.
            unsafe { CoUninitialize() };
        }
    }
}

struct Interface(NonNull<c_void>);

impl Interface {
    fn acquire(call: impl FnOnce(*mut *mut c_void) -> i32) -> Option<Self> {
        let mut raw = null_mut();
        (call(&mut raw) >= 0)
            .then(|| NonNull::new(raw).map(Self))
            .flatten()
    }

    fn as_ptr(&self) -> *mut c_void {
        self.0.as_ptr()
    }

    /// `slot` and `F` must match the documented vtable of this COM interface.
    unsafe fn entry<F: Copy>(&self, slot: usize) -> F {
        let table = *self.0.cast::<*const *const c_void>().as_ptr();
        std::mem::transmute_copy(&*table.add(slot))
    }

    /// Queries this COM object for `iid` via `IUnknown::QueryInterface` (slot 0).
    unsafe fn query_interface(&self, iid: &Guid) -> Option<Self> {
        let qi = self
            .entry::<unsafe extern "system" fn(*mut c_void, *const Guid, *mut *mut c_void) -> i32>(
                0,
            );
        Self::acquire(|out| qi(self.as_ptr(), iid, out))
    }
}

impl Drop for Interface {
    fn drop(&mut self) {
        // Every interface used here inherits IUnknown, with Release at slot 2.
        unsafe {
            let release = self.entry::<unsafe extern "system" fn(*mut c_void) -> u32>(2);
            release(self.as_ptr());
        }
    }
}

fn peak_is_silent(peak: Option<f32>) -> bool {
    matches!(peak, Some(value) if value.is_finite() && (0.0..=SILENCE_PEAK_EPSILON).contains(&value))
}

fn confirm_silent_window(
    samples: usize,
    interval: Duration,
    mut sample_once: impl FnMut() -> Option<bool>,
    mut sleep_fn: impl FnMut(Duration),
) -> Option<bool> {
    if samples == 0 {
        return None;
    }
    for index in 0..samples {
        if index > 0 {
            sleep_fn(interval);
        }
        if !sample_once()? {
            return Some(false);
        }
    }
    Some(true)
}

pub fn playback_is_idle() -> bool {
    // Every COM call stays on this thread. Out pointers are owned by Interface
    // and released before the apartment guard uninitializes COM.
    unsafe { probe() }.unwrap_or(false)
}

unsafe fn probe() -> Option<bool> {
    let mut session = 0;
    if ProcessIdToSessionId(GetCurrentProcessId(), &mut session) == 0
        || session != WTSGetActiveConsoleSessionId()
    {
        return None;
    }
    let init = CoInitializeEx(null_mut(), 0);
    if init < 0 && init != RPC_E_CHANGED_MODE {
        return None;
    }
    let _apartment = Apartment(init >= 0);
    let enumerator = Interface::acquire(|out| {
        CoCreateInstance(
            &DEVICE_ENUMERATOR,
            null_mut(),
            CLSCTX_ALL,
            &DEVICE_ENUMERATOR_IID,
            out,
        )
    })?;

    // Fast path: return immediately with no sleep or meter queries when no
    // active render endpoint has an AudioSessionStateActive session.
    if !any_device_has_active_session(&enumerator)? {
        return Some(true);
    }

    // Active session detected: require silent endpoint and active-session peaks
    // across every sample in the 440 ms window. Unknown/error/nonzero = busy.
    confirm_silent_window(
        ACTIVE_SILENCE_SAMPLES,
        ACTIVE_SAMPLE_INTERVAL,
        || all_devices_peak_silent(&enumerator),
        thread::sleep,
    )
}

unsafe fn list_active_render_devices(enumerator: &Interface) -> Option<(Interface, u32)> {
    // IMMDeviceEnumerator::EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE).
    let list = enumerator
        .entry::<unsafe extern "system" fn(*mut c_void, i32, u32, *mut *mut c_void) -> i32>(3);
    let devices = Interface::acquire(|out| list(enumerator.as_ptr(), 0, 1, out))?;
    let count = devices.entry::<unsafe extern "system" fn(*mut c_void, *mut u32) -> i32>(3);
    let mut device_count = 0;
    if count(devices.as_ptr(), &mut device_count) < 0 || device_count == 0 {
        return None;
    }
    Some((devices, device_count))
}

unsafe fn session_enumerator(device: &Interface) -> Option<(Interface, i32)> {
    let activate = device.entry::<unsafe extern "system" fn(
        *mut c_void,
        *const Guid,
        u32,
        *mut c_void,
        *mut *mut c_void,
    ) -> i32>(3);
    let manager = Interface::acquire(|out| {
        activate(
            device.as_ptr(),
            &SESSION_MANAGER_IID,
            CLSCTX_ALL,
            null_mut(),
            out,
        )
    })?;
    // IAudioSessionManager2 adds GetSessionEnumerator after the two base methods.
    let enumerate =
        manager.entry::<unsafe extern "system" fn(*mut c_void, *mut *mut c_void) -> i32>(5);
    let sessions = Interface::acquire(|out| enumerate(manager.as_ptr(), out))?;
    let count = sessions.entry::<unsafe extern "system" fn(*mut c_void, *mut i32) -> i32>(3);
    let mut session_count = 0;
    if count(sessions.as_ptr(), &mut session_count) < 0 || session_count < 0 {
        return None;
    }
    Some((sessions, session_count))
}

unsafe fn meter_peak(meter: &Interface) -> Option<f32> {
    // IAudioMeterInformation::GetPeakValue is slot 3 after IUnknown.
    let get_peak = meter.entry::<unsafe extern "system" fn(*mut c_void, *mut f32) -> i32>(3);
    let mut peak = f32::NAN;
    if get_peak(meter.as_ptr(), &mut peak) < 0 {
        return None;
    }
    Some(peak)
}

unsafe fn endpoint_peak_is_silent(device: &Interface) -> Option<bool> {
    let activate = device.entry::<unsafe extern "system" fn(
        *mut c_void,
        *const Guid,
        u32,
        *mut c_void,
        *mut *mut c_void,
    ) -> i32>(3);
    let meter = Interface::acquire(|out| {
        activate(
            device.as_ptr(),
            &AUDIO_METER_IID,
            CLSCTX_ALL,
            null_mut(),
            out,
        )
    })?;
    Some(peak_is_silent(meter_peak(&meter)))
}

unsafe fn session_peak_is_silent(session: &Interface) -> Option<bool> {
    let meter = session.query_interface(&AUDIO_METER_IID)?;
    Some(peak_is_silent(meter_peak(&meter)))
}

unsafe fn any_device_has_active_session(enumerator: &Interface) -> Option<bool> {
    let (devices, device_count) = list_active_render_devices(enumerator)?;
    let item =
        devices.entry::<unsafe extern "system" fn(*mut c_void, u32, *mut *mut c_void) -> i32>(4);
    for index in 0..device_count {
        let device = Interface::acquire(|out| item(devices.as_ptr(), index, out))?;
        let (sessions, session_count) = session_enumerator(&device)?;
        let get_session =
            sessions
                .entry::<unsafe extern "system" fn(*mut c_void, i32, *mut *mut c_void) -> i32>(4);
        for s_idx in 0..session_count {
            let session = Interface::acquire(|out| get_session(sessions.as_ptr(), s_idx, out))?;
            let get_state =
                session.entry::<unsafe extern "system" fn(*mut c_void, *mut i32) -> i32>(3);
            let mut state = 0;
            if get_state(session.as_ptr(), &mut state) < 0 || !(0..=2).contains(&state) {
                return None;
            }
            if state == 1 {
                return Some(true);
            }
        }
    }
    Some(false)
}

unsafe fn all_devices_peak_silent(enumerator: &Interface) -> Option<bool> {
    let (devices, device_count) = list_active_render_devices(enumerator)?;
    let item =
        devices.entry::<unsafe extern "system" fn(*mut c_void, u32, *mut *mut c_void) -> i32>(4);
    for index in 0..device_count {
        let device = Interface::acquire(|out| item(devices.as_ptr(), index, out))?;
        if !endpoint_peak_is_silent(&device)? {
            return Some(false);
        }
        let (sessions, session_count) = session_enumerator(&device)?;
        let get_session =
            sessions
                .entry::<unsafe extern "system" fn(*mut c_void, i32, *mut *mut c_void) -> i32>(4);
        for s_idx in 0..session_count {
            let session = Interface::acquire(|out| get_session(sessions.as_ptr(), s_idx, out))?;
            let get_state =
                session.entry::<unsafe extern "system" fn(*mut c_void, *mut i32) -> i32>(3);
            let mut state = 0;
            if get_state(session.as_ptr(), &mut state) < 0 || !(0..=2).contains(&state) {
                return None;
            }
            if state == 1 && !session_peak_is_silent(&session)? {
                return Some(false);
            }
        }
    }
    Some(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn peak_silence_respects_mixer_floor_and_rejects_unknown_or_audible() {
        assert!(peak_is_silent(Some(0.0)));
        assert!(peak_is_silent(Some(-0.0)));
        assert!(peak_is_silent(Some(2.328_306_4e-10))); // 1-LSB WASAPI mixer floor.
        assert!(peak_is_silent(Some(SILENCE_PEAK_EPSILON)));
        assert!(!peak_is_silent(None));
        assert!(!peak_is_silent(Some(f32::NAN)));
        assert!(!peak_is_silent(Some(f32::INFINITY)));
        assert!(!peak_is_silent(Some(-0.001)));
        assert!(!peak_is_silent(Some(1.1e-6)));
        assert!(!peak_is_silent(Some(1e-5)));
        assert!(!peak_is_silent(Some(0.25)));
    }

    #[test]
    fn silent_window_requires_every_sample_and_short_circuits_on_activity() {
        let mut sleeps = Vec::new();
        let mut calls = 0;
        let res = confirm_silent_window(
            ACTIVE_SILENCE_SAMPLES,
            ACTIVE_SAMPLE_INTERVAL,
            || {
                calls += 1;
                Some(true)
            },
            |d| sleeps.push(d),
        );
        assert_eq!(res, Some(true));
        assert_eq!(calls, 5);
        assert_eq!(sleeps, vec![ACTIVE_SAMPLE_INTERVAL; 4]);
        let total: Duration = sleeps.into_iter().sum();
        assert_eq!(total, Duration::from_millis(440));

        // First sample nonzero -> stop immediately with zero sleeps.
        let mut sleeps = Vec::new();
        let mut calls = 0;
        let res = confirm_silent_window(
            ACTIVE_SILENCE_SAMPLES,
            ACTIVE_SAMPLE_INTERVAL,
            || {
                calls += 1;
                Some(false)
            },
            |d| sleeps.push(d),
        );
        assert_eq!(res, Some(false));
        assert_eq!(calls, 1);
        assert!(sleeps.is_empty());

        // Late burst on final sample -> busy.
        let mut calls = 0;
        let res = confirm_silent_window(
            ACTIVE_SILENCE_SAMPLES,
            ACTIVE_SAMPLE_INTERVAL,
            || {
                calls += 1;
                Some(calls < 5)
            },
            |_| {},
        );
        assert_eq!(res, Some(false));
        assert_eq!(calls, 5);

        // Unknown / COM error sample -> None (treated as busy by playback_is_idle).
        let mut calls = 0;
        let res = confirm_silent_window(
            ACTIVE_SILENCE_SAMPLES,
            ACTIVE_SAMPLE_INTERVAL,
            || {
                calls += 1;
                if calls == 3 {
                    None
                } else {
                    Some(true)
                }
            },
            |_| {},
        );
        assert_eq!(res, None);
        assert_eq!(calls, 3);

        // Zero-length confirmation window fails closed.
        assert_eq!(
            confirm_silent_window(0, ACTIVE_SAMPLE_INTERVAL, || Some(true), |_| {}),
            None
        );
    }
}
