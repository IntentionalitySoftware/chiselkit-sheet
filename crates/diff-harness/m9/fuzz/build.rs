use std::{env, fs, path::PathBuf};

fn main() {
    let source = "../../../../oracle/ironcalc-upstream/base/src/functions/mod.rs";
    println!("cargo:rerun-if-changed={source}");
    let text = fs::read_to_string(source).unwrap();
    let table = text
        .split_once("\nimpl_function_lookup! {")
        .unwrap()
        .1
        .split_once("\n}")
        .unwrap()
        .0;
    let mut fields = Vec::new();
    for line in table.lines().map(str::trim) {
        if let Some((field, _)) = line.split_once("=>") {
            if !line.starts_with("//") {
                fields.push(field.trim().to_string());
            }
        }
    }
    let mut out = format!(
        "const REGISTRY_FIELDS: usize = {};\nfn registry_names() -> Vec<String> {{ let en = pristine::language::get_language(\"en\").unwrap(); vec![",
        fields.len()
    );
    for field in &fields {
        out.push_str(&format!("en.functions.{field}.clone(),"));
    }
    out.push_str("] }\n");
    fs::write(
        PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("registry.rs"),
        out,
    )
    .unwrap();
}
