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
    let mut out = "fn catalog() -> serde_json::Value { let en = ironcalc_base::language::get_language(\"en\").unwrap(); let mut entries = Vec::new();".to_string();
    let mut financial = false;
    for line in table.lines().map(str::trim) {
        if line.starts_with("//") {
            financial = line == "// Financial";
        } else if let Some((field, _)) = line.split_once("=>") {
            out.push_str(&format!(
                "entries.push((&en.functions.{}, {}));\n",
                field.trim(),
                financial
            ));
        }
    }
    out.push_str("serde_json::json!(entries) }");
    fs::write(
        PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("catalog.rs"),
        out,
    )
    .unwrap();
}
