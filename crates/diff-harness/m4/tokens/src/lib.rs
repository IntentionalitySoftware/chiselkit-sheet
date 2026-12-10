#[cfg(test)]
mod tests {
    use std::{
        env,
        fs::File,
        io::{BufRead, BufReader},
    };
    use tiktoken_rs::o200k_base;

    #[test]
    fn count_actual_wire_bytes() {
        let bpe = o200k_base().unwrap();
        assert_eq!(bpe.encode_ordinary("hello world").len(), 2);
        let file = File::open(env::var_os("M4_TRANSCRIPT").expect("run tests/m4/gate.py")).unwrap();
        let mut count = [0usize; 2];
        let mut maxima = [0usize; 2];
        let mut refreshed = 0;
        for line in BufReader::new(file).lines() {
            let (case, kind, wire): (String, String, String) =
                serde_json::from_str(&line.unwrap()).unwrap();
            let n = bpe.encode_ordinary(&wire).len();
            let (i, budget) = match kind.as_str() {
                "digest" => (0, 1500),
                "refresh" => {
                    refreshed += 1;
                    (0, 1500)
                }
                "triple" => (1, 200),
                _ => panic!("unknown transcript kind"),
            };
            println!("{case} {kind}: {n}/{budget} o200k_base tokens");
            assert!(
                (1..=budget).contains(&n),
                "{case} {kind}: {n} > {budget} or empty"
            );
            maxima[i] = maxima[i].max(n);
            count[i] += 1;
        }
        assert!(
            count[1] > 0
                && count[0] == count[1] + refreshed
                && (refreshed == 0 || refreshed == count[1]),
            "unpaired token checks"
        );
        println!(
            "{} books: max digest={} triple={}",
            count[1], maxima[0], maxima[1]
        );
    }
}
