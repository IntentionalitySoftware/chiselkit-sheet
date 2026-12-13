//! Hostile argument pool, the deterministic sweep tuples and the random formula strategy.

use proptest::prelude::*;
use std::fmt;

/// Argument atoms. No text literal contains "NaN" or "inf", so any such text
/// in a result was produced by the engine.
pub const ATOMS: &[&str] = &[
    "0",
    "ROUND(-0.1,0)",
    "1",
    "-1",
    "0.5",
    "2",
    "9007199254740992",
    "1E16",
    "-1E16",
    "1E308",
    "-1E308",
    "1E-308",
    "1E9",
    "-1E9",
    "1E5",
    "ACOS({2})",
    "ACOS({2;0.5})",
    "LET(x,ACOS({2}),VSTACK(0,x,1))",
    "LET(x,ACOS({2}),VSTACK(0,x,0,0,0,0,0,0,0,0,1,0,0,2,x,0,0,0,0,0,0))",
    "LET(x,ACOS({2}),VSTACK(0,x,0,0,0,0,0,0,0,0,-1,0,0,-2,x,0,0,0,0,0,0))",
    "{1E308}*10",
    "{1E308}+{1E308}",
    "-{1E308}*10",
    "1E308*10",
    "1/0",
    "NA()",
    "#VALUE!",
    "#N/A",
    "TRUE",
    "FALSE",
    "\"\"",
    "\"abc\"",
    "\"2024-01-01\"",
    "{1,2;3,4}",
    "SEQUENCE(3)",
    "DA1:DA6",
    "DA1",
    "DA9",
];

const NAN: &str = "ACOS({2})";
const NAN2: &str = "ACOS({2;0.5})";
const NAN3: &str = "LET(x,ACOS({2}),VSTACK(0,x,1))";
const NAN_LONG: &str = "LET(x,ACOS({2}),VSTACK(0,x,0,0,0,0,0,0,0,0,1,0,0,2,x,0,0,0,0,0,0))";
const NAN_LONG_NEG: &str = "LET(x,ACOS({2}),VSTACK(0,x,0,0,0,0,0,0,0,0,-1,0,0,-2,x,0,0,0,0,0,0))";
const INF: &str = "{1E308}*10";

/// Fixed hostile argument tuples applied to every registry function. An empty
/// string is an empty argument, e.g. F(,1).
pub fn sweep_tuples() -> Vec<Vec<&'static str>> {
    let mut tuples: Vec<Vec<&'static str>> = vec![vec![]];
    for atom in ATOMS {
        tuples.push(vec![atom]);
    }
    let more: &[&[&str]] = &[
        &["", "1"],
        &["1", ""],
        &["2", "1E9"],
        &["2", "-1E9"],
        &["2", "1E5"],
        &["2", "-1E308"],
        &["2", "1E308"],
        &["1E308", "1E308"],
        &["-1E16", "-1E16"],
        &["1E16", "0.5"],
        &[NAN, "1"],
        &["1", NAN],
        &[NAN3, "1"],
        &[NAN3, "2"],
        &["1", NAN3],
        &[NAN2, NAN2],
        &[NAN_LONG, "1"],
        &[NAN_LONG, "0.5"],
        &["1", NAN_LONG],
        &[NAN_LONG, NAN_LONG],
        &[NAN_LONG_NEG, "1"],
        &[NAN_LONG_NEG, "0.5"],
        &[INF, "1"],
        &["1", INF],
        &["{1,2;3,4}", "-1"],
        &["{1,2;3,4}", "1E9"],
        &["SEQUENCE(3)", "-1E308"],
        &["DA1:DA6", "1"],
        &["DA1:DA6", "1E9"],
        &["\"abc\"", "1E5"],
        &["\"abc\"", "-1"],
        &["\"2024-01-01\"", "1E16"],
        &["1", "2", "3"],
        &["2", "1E9", "1"],
        &["1", "1", "1E9"],
        &["1E308", "1E308", "1E308"],
        &["-1E308", "-1E308", "-1E308"],
        &[NAN3, NAN3, NAN3],
        &["DA1:DA6", "\"abc\"", "DA1:DA6"],
        &["SEQUENCE(3)", "1", "-1"],
        &["0.5", "0.5", "0.5", "0.5"],
        &["1E9", "1E9", "1E9", "1E9"],
        &[NAN3, "1", "1", "1", "1"],
        &["-1E16", "-1E16", "-1E16", "-1E16", "-1E16"],
        &["1", "", "", "", "1"],
    ];
    tuples.extend(more.iter().map(|t| t.to_vec()));
    tuples
}

/// Wrappers around each sweep call: as is, and coerced to text so that a NaN
/// or infinity hidden in a number surfaces as text.
pub const SWEEP_WRAPPERS: &[(&str, &str)] = &[("", ""), ("", "&\"\"")];

/// One sweep case: a registry function applied to a tuple inside a wrapper.
pub fn sweep_formula(name: &str, tuple: &[&str], (open, close): (&str, &str)) -> String {
    format!("={open}{name}({}){close}", tuple.join(","))
}

/// Result dimensions (rows, columns) whose usize products straddle 2^16,
/// 2^32 and 2^34 (a product that wraps on wasm32 but not on 64-bit hosts),
/// the sheet limits (1048576 x 16384) and the 1,000,000-element array limit.
pub const DIMENSIONS: &[(&str, &str)] = &[
    ("1048576", "4096"),
    ("4096", "1048576"),
    ("524288", "8192"),
    ("262144", "16384"),
    ("1048576", "8192"),
    ("1048576", "12288"),
    ("1048576", "16384"),
    ("1000000", "4295"),
    ("1048576", "4097"),
    ("65536", "65536"),
    ("65536", "16384"),
    ("65537", "65537"),
    ("16384", "16384"),
    ("4294967296", "1"),
    ("1", "4294967296"),
    ("4294967297", "4294967297"),
    ("1000", "1000"),
    ("1000", "1001"),
    ("1048576", "1"),
    ("1", "16384"),
];

/// Array constructors and array consumers sized by {r} rows and {c} columns.
pub const CONSTRUCTORS: &[(&str, &str)] = &[
    ("SEQUENCE", "SEQUENCE({r},{c})"),
    ("SEQUENCE", "SEQUENCE({r},{c},1,0)"),
    ("RANDARRAY", "RANDARRAY({r},{c})"),
    ("RANDARRAY", "RANDARRAY({r},{c},1,9,TRUE)"),
    ("MAKEARRAY", "MAKEARRAY({r},{c},LAMBDA(i,j,i*j))"),
    ("EXPAND", "EXPAND(1,{r},{c})"),
    ("EXPAND", "EXPAND({1,2;3,4},{r},{c},0)"),
    ("WRAPROWS", "WRAPROWS(SEQUENCE(1,8),{r})"),
    ("WRAPROWS", "WRAPROWS(SEQUENCE(1,8),{c},0)"),
    ("WRAPCOLS", "WRAPCOLS(SEQUENCE(8),{r})"),
    ("WRAPCOLS", "WRAPCOLS(SEQUENCE(8),{c},0)"),
    ("CHOOSEROWS", "CHOOSEROWS(SEQUENCE(3,2),{r},-{r})"),
    ("CHOOSECOLS", "CHOOSECOLS(SEQUENCE(2,3),{c},-{c})"),
    ("TAKE", "TAKE(SEQUENCE(3,3),{r},{c})"),
    ("DROP", "DROP(SEQUENCE(3,3),{r},-{c})"),
    ("INDEX", "INDEX(SEQUENCE(3,3),{r},{c})"),
    ("MUNIT", "MUNIT({r})"),
    ("MUNIT", "MUNIT({c})"),
    ("ROWS", "ROWS(SEQUENCE({r},{c}))"),
    ("SUM", "SUM(EXPAND(0,{r},{c},1))"),
    ("TOCOL", "TOCOL(SEQUENCE({r},{c}))"),
];

/// The dimension cases: every constructor at every dimension pair, in a fixed
/// order, each distinct formula once.
pub fn dimension_cases() -> Vec<(&'static str, String)> {
    let mut seen = std::collections::HashSet::new();
    let mut cases = Vec::new();
    for (name, template) in CONSTRUCTORS {
        for (rows, cols) in DIMENSIONS {
            let formula = format!("={}", template.replace("{r}", rows).replace("{c}", cols));
            if seen.insert(formula.clone()) {
                cases.push((*name, formula));
            }
        }
    }
    cases
}

#[derive(Clone, Debug)]
pub enum Expr {
    Atom(&'static str),
    Empty,
    Call(usize, Vec<Expr>),
}

pub struct Shown<'a> {
    pub expr: &'a Expr,
    pub names: &'a [String],
}

impl fmt::Display for Shown<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self.expr {
            Expr::Atom(a) => f.write_str(a),
            Expr::Empty => Ok(()),
            Expr::Call(i, args) => {
                write!(f, "{}(", self.names[*i])?;
                for (k, a) in args.iter().enumerate() {
                    if k > 0 {
                        f.write_str(",")?;
                    }
                    write!(
                        f,
                        "{}",
                        Shown {
                            expr: a,
                            names: self.names
                        }
                    )?;
                }
                f.write_str(")")
            }
        }
    }
}

/// Call depth of registry functions in the tree (atoms add at most 3 levels).
pub fn depth(expr: &Expr) -> usize {
    match expr {
        Expr::Call(_, args) => 1 + args.iter().map(depth).max().unwrap_or(0),
        _ => 0,
    }
}

/// A registry call at the top, arguments drawn from the atom pool, empty
/// arguments and nested registry calls (registry call depth at most 3), arity 0..=5.
pub fn formula(functions: usize) -> impl Strategy<Value = Expr> {
    let leaf = prop::sample::select(ATOMS).prop_map(Expr::Atom);
    let nested = leaf.prop_recursive(2, 16, 5, move |inner| {
        (
            0..functions,
            prop::collection::vec(prop_oneof![9 => inner, 1 => Just(Expr::Empty)], 0..=5),
        )
            .prop_map(|(f, args)| Expr::Call(f, args))
    });
    (
        0..functions,
        prop::collection::vec(prop_oneof![9 => nested, 1 => Just(Expr::Empty)], 0..=5),
    )
        .prop_map(|(f, args)| Expr::Call(f, args))
}
