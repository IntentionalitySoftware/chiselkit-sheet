fn main() -> Result<(), String> {
    for path in std::env::args().skip(1) {
        let path = std::path::Path::new(&path);
        let ops = std::fs::read_to_string(path).map_err(|e| e.to_string())?;
        let report = m2_bench::measure(&ops)?;
        println!(
            "native {} {report}",
            path.file_stem().unwrap().to_string_lossy()
        );
    }
    Ok(())
}
