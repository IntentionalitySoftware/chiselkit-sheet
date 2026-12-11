use serde::Deserialize;

pub type Addr = (u32, i32, i32);

#[derive(Deserialize)]
pub struct Scenario {
    pub sheets: Vec<(u32, String)>,
    pub names: Vec<(String, String)>,
    pub steps: Vec<Step>,
}

#[derive(Deserialize)]
pub struct Step {
    pub cells: Vec<(u32, i32, i32, String)>,
    pub targets: Vec<Addr>,
    #[serde(default)]
    pub rejected_after: Vec<(u32, i32, i32, String)>,
}

pub fn scenario() -> Scenario {
    serde_json::from_reader(std::io::stdin().lock()).unwrap()
}

pub const CLOCK: i64 = 1_700_000_000_000;
