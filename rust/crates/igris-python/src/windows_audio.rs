//! In-process Windows Core Audio playback check for notification speech.

use std::ffi::c_void;
use std::ptr::{null_mut, NonNull};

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
const CLSCTX_ALL: u32 = 23;
const RPC_E_CHANGED_MODE: i32 = 0x80010106_u32 as i32;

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

    // IMMDeviceEnumerator::EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE).
    let list = enumerator
        .entry::<unsafe extern "system" fn(*mut c_void, i32, u32, *mut *mut c_void) -> i32>(3);
    let devices = Interface::acquire(|out| list(enumerator.as_ptr(), 0, 1, out))?;
    let count = devices.entry::<unsafe extern "system" fn(*mut c_void, *mut u32) -> i32>(3);
    let item =
        devices.entry::<unsafe extern "system" fn(*mut c_void, u32, *mut *mut c_void) -> i32>(4);
    let mut device_count = 0;
    if count(devices.as_ptr(), &mut device_count) < 0 || device_count == 0 {
        return None;
    }
    for index in 0..device_count {
        let device = Interface::acquire(|out| item(devices.as_ptr(), index, out))?;
        if !endpoint_is_idle(&device)? {
            return Some(false);
        }
    }
    Some(true)
}

unsafe fn endpoint_is_idle(device: &Interface) -> Option<bool> {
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
    let item =
        sessions.entry::<unsafe extern "system" fn(*mut c_void, i32, *mut *mut c_void) -> i32>(4);
    let mut session_count = 0;
    if count(sessions.as_ptr(), &mut session_count) < 0 || session_count < 0 {
        return None;
    }
    for index in 0..session_count {
        let session = Interface::acquire(|out| item(sessions.as_ptr(), index, out))?;
        let get_state = session.entry::<unsafe extern "system" fn(*mut c_void, *mut i32) -> i32>(3);
        let mut state = 0;
        if get_state(session.as_ptr(), &mut state) < 0 || !(0..=2).contains(&state) {
            return None;
        }
        if state == 1 {
            // AudioSessionStateActive
            return Some(false);
        }
    }
    Some(true)
}
