use proptest::prelude::*;
use proptest::test_runner::{Config, RngSeed, TestRunner};
use std::io::{self, Write};

fn main() {
    let mut args = std::env::args().skip(1);
    let config = Config {
        rng_seed: RngSeed::Fixed(args.next().unwrap().parse().unwrap()),
        cases: args.next().unwrap().parse().unwrap(),
        failure_persistence: None,
        ..Config::default()
    };
    let strategy = (
        2u8..90,
        0u8..4,
        prop::bool::ANY,
        30u8..=64,
        prop::collection::vec((0u8..12, any::<u8>(), any::<u8>()), 2..32),
    );
    TestRunner::new(config)
        .run(&strategy, |case| {
            println!("{}", serde_json::to_string(&case).unwrap());
            io::stdout().flush().unwrap();
            let mut answer = String::new();
            assert!(io::stdin().read_line(&mut answer).unwrap() > 0);
            if answer.trim() == "ok" {
                Ok(())
            } else {
                Err(TestCaseError::fail(answer))
            }
        })
        .unwrap();
}
