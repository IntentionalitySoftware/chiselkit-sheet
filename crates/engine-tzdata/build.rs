use std::{env, path::Path};

fn main() {
    println!("cargo:rerun-if-changed=tz");
    chrono_tz_build::main(Path::new(&env::var("OUT_DIR").unwrap()), false, false);
}
