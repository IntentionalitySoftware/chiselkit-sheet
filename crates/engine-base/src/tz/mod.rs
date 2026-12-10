#[cfg(feature = "tz_db")]
mod os_tz;
#[cfg(feature = "tz_db")]
pub(crate) use os_tz::*;
#[cfg(not(feature = "tz_db"))]
mod utc_tz;
#[cfg(not(feature = "tz_db"))]
pub(crate) use utc_tz::*;
