//! Write-time admission of formulas (Milestone 5).
//!
//! Before IronCalc's recursive parser or evaluator sees a formula, engine-core
//! checks it twice, without building a syntax tree:
//!
//! * its syntactic nesting is at most [`MAX_NESTING`]: atoms are 0, and a
//!   call, an explicit group, a unary operator or a binary operator adds one
//!   to its deepest operand, with operators bound as IronCalc's parser binds
//!   them (`crate::nesting`);
//! * every function it calls, on any branch, is installed in this build's
//!   tier. The tiers come from the workspace manifest `tiers.toml`.
//!
//! Unknown names are not rejected: IronCalc evaluates them to `#NAME?`.

use engine_base::expressions::lexer::{Lexer, LexerMode};
use engine_base::expressions::token::TokenType;
use engine_base::language::get_language;
use engine_base::locale::get_locale;
use engine_base::types::Workbook as Book;

/// The Cargo feature (and `tiers.toml` table) of each tier.
pub const TIERS: [&str; 4] = ["tier0_calc", "tier1_table", "tier2_finance", "tier3_full"];

/// Excel's formula nesting limit.
pub const MAX_NESTING: u32 = 64;

/// `(name, tier)` of every function a tier below `tier3_full` installs.
const LOWER_TIERS: &[(&str, u8)] = include!(concat!(env!("OUT_DIR"), "/tier_table.rs"));

/// The tier this build installs.
pub const INSTALLED: u8 = if cfg!(feature = "tier3_full") {
    3
} else if cfg!(feature = "tier2_finance") {
    2
} else if cfg!(feature = "tier1_table") {
    1
} else {
    0
};

/// The tier a function needs, or `None` for a name IronCalc does not know.
pub fn required_tier(name: &str) -> Option<u8> {
    let upper = name.to_uppercase();
    let bare = upper
        .trim_start_matches("_XLFN._XLWS.")
        .trim_start_matches("_XLFN.");
    if let Some((_, tier)) = LOWER_TIERS.iter().find(|(n, _)| *n == bare) {
        return Some(*tier);
    }
    let language = get_language("en").ok()?;
    language.functions.lookup(bare).map(|_| 3)
}

/// What IronCalc parses of an input: the formula after `=`, or the whole
/// input when it starts with a sign and is not a number.
pub fn formula_text(input: &str) -> Option<&str> {
    if let Some(body) = input.strip_prefix('=') {
        return (!body.is_empty()).then_some(body);
    }
    let body = input.strip_prefix(['+', '-'])?;
    (!body.is_empty() && body.trim().parse::<f64>().is_err()).then_some(input)
}

/// Rejects `formula` (without its leading `=`) when it nests deeper than
/// [`MAX_NESTING`] or calls a function above the installed tier.
pub fn admit(formula: &str, at: impl Fn() -> String) -> Result<(), String> {
    admit_in(formula, LexerMode::A1, at)
}

fn admit_in(formula: &str, mode: LexerMode, at: impl Fn() -> String) -> Result<(), String> {
    let depth = crate::nesting::depth(formula, mode.clone(), MAX_NESTING);
    if depth > MAX_NESTING {
        return Err(format!(
            "FormulaNestingExceeded {{ depth: {depth}, limit: {MAX_NESTING} }} at {}",
            at()
        ));
    }
    let tokens = tokens(formula, mode);
    for (i, token) in tokens.iter().enumerate() {
        let name = match token {
            TokenType::Ident(name) => name.clone(),
            TokenType::Boolean(b) => if *b { "TRUE" } else { "FALSE" }.to_string(),
            _ => continue,
        };
        if tokens.get(i + 1) != Some(&TokenType::LeftParenthesis) {
            continue;
        }
        if let Some(tier) = required_tier(&name).filter(|t| *t > INSTALLED) {
            return Err(format!(
                "CapabilityNotInstalled {{ required_tier: {} }}: {} at {}; installed {}",
                TIERS[tier as usize],
                name.to_uppercase(),
                at(),
                TIERS[INSTALLED as usize]
            ));
        }
    }
    Ok(())
}

/// Rejects a formula (without its leading `=`) nested deeper than
/// [`MAX_NESTING`], before anything parses it: the guard of importers that
/// must parse a formula to store it.
pub fn admit_nesting(formula: &str) -> Result<(), String> {
    match nesting_of(formula) {
        depth if depth > MAX_NESTING => Err(format!(
            "FormulaNestingExceeded {{ depth: {depth}, limit: {MAX_NESTING} }}"
        )),
        _ => Ok(()),
    }
}

/// The syntactic nesting of `formula` (without its leading `=`) on
/// IronCalc's grammar; `MAX_NESTING + 1` for anything deeper.
pub fn nesting_of(formula: &str) -> u32 {
    crate::nesting::depth(formula, LexerMode::A1, MAX_NESTING)
}

fn tokens(formula: &str, mode: LexerMode) -> Vec<TokenType> {
    let (Ok(locale), Ok(language)) = (get_locale("en"), get_language("en")) else {
        return Vec::new();
    };
    let mut lexer = Lexer::new(formula, mode, locale, language);
    std::iter::from_fn(|| Some(lexer.next_token()))
        .take_while(|t| *t != TokenType::EOF)
        .collect()
}

/// Admits every formula of a workbook that did not come through the write
/// path, such as an imported .xlsx file, before IronCalc parses any of
/// them: cell formulas (stored in R1C1 form), defined names, named
/// functions and conditional formatting rules (A1 form). Returns the deepest nesting
/// a formula evaluation can reach: the deepest formula plus the deepest name
/// it can expand.
pub fn admit_workbook(book: &Book) -> Result<u32, String> {
    use engine_base::cf_types::CfRule;
    let mut formulas = 0;
    let mut names = 0;
    let check = |text: &str, mode: LexerMode, deepest: &mut u32, at: &dyn Fn() -> String| {
        let body = text.trim();
        let body = body.strip_prefix('=').unwrap_or(body);
        admit_in(body, mode.clone(), at)?;
        *deepest = (*deepest).max(crate::nesting::depth(body, mode, MAX_NESTING));
        Ok::<(), String>(())
    };
    for sheet in &book.worksheets {
        for (i, formula) in sheet.shared_formulas.iter().enumerate() {
            check(formula, LexerMode::R1C1, &mut formulas, &|| {
                format!("formula {i} of sheet {}", sheet.name)
            })?;
        }
        for (i, cf) in sheet.conditional_formatting.iter().enumerate() {
            let at = || format!("conditional format {i} of sheet {}", sheet.name);
            let mut texts: Vec<&str> = Vec::new();
            match &cf.cf_rule {
                CfRule::CellIs {
                    formula, formula2, ..
                } => {
                    texts.push(formula);
                    texts.extend(formula2.as_deref());
                }
                CfRule::Formula { formula, .. } => texts.push(formula),
                CfRule::ColorScale { thresholds } => {
                    texts.extend(thresholds.iter().filter_map(|t| cfvo(&t.cfvo)));
                }
                CfRule::DataBar { min, max, .. } => {
                    texts.extend(min.iter().chain(max.iter()).filter_map(cfvo));
                }
                CfRule::IconSet { thresholds, .. } => {
                    texts.extend(thresholds.iter().filter_map(|t| cfvo(&t.cfvo)));
                }
                CfRule::IconRating { thresholds, .. } => {
                    texts.extend(thresholds.iter().filter_map(|(c, _)| cfvo(c)));
                }
                _ => {}
            }
            for text in texts {
                check(text, LexerMode::A1, &mut formulas, &at)?;
            }
        }
    }
    for name in &book.defined_names {
        check(&name.formula, LexerMode::A1, &mut names, &|| {
            format!("the definition of {}", name.name)
        })?;
    }
    for function in &book.named_functions {
        check(&function.formula, LexerMode::A1, &mut names, &|| {
            format!("the definition of {}", function.name)
        })?;
    }
    Ok(formulas + names)
}

fn cfvo(c: &engine_base::cf_types::Cfvo) -> Option<&str> {
    match c {
        engine_base::cf_types::Cfvo::Formula(f) => Some(f),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn depth(formula: &str) -> u32 {
        crate::nesting::depth(formula, LexerMode::A1, 1000)
    }

    #[test]
    fn nesting_counts_calls_groups_and_operators() {
        assert_eq!(depth("7"), 0);
        assert_eq!(depth("A1"), 0);
        assert_eq!(depth("SUM(1)"), 1);
        assert_eq!(depth("SUM()"), 1);
        assert_eq!(depth("(7)"), 1);
        assert_eq!(depth("-7"), 1);
        assert_eq!(depth("1+2*3"), 2);
        assert_eq!(depth("1*2+3*4"), 2);
        assert_eq!(depth("-2^2"), 2);
        assert_eq!(depth("SUM(1,2,3)"), 1);
        assert_eq!(depth("SUM(1,SUM(2),3)"), 2);
        assert_eq!(depth("IF(A1>0,SUM(A1:A3),-B1)"), 2);
        assert_eq!(depth("\"((((SUM(\""), 0);
        assert_eq!(depth("{1,2;3,4}"), 0);
        assert_eq!(depth("SUM({1,2;3,4})+1"), 2);
        assert_eq!(depth("LAMBDA(v,v*2)(A2)"), 3);
        assert_eq!(depth("A1:B2"), 0);
        assert_eq!(depth("A1:INDEX(B1:B3,2)"), 2);
        assert_eq!(depth("5%"), 1);
        assert_eq!(depth("A1#"), 1);
        assert_eq!(depth("(A1,B1)"), 2);
        for n in [1usize, 2, 63, 64, 65, 200] {
            let n32 = n as u32;
            assert_eq!(
                depth(&format!("{}7{}", "SUM(".repeat(n), ")".repeat(n))),
                n32
            );
            assert_eq!(depth(&format!("{}7{}", "(".repeat(n), ")".repeat(n))), n32);
            assert_eq!(depth(&format!("{}7", "-".repeat(n))), n32);
            assert_eq!(depth(&format!("7{}", "+0".repeat(n))), n32);
            let mixed = format!(
                "{}{}7{}",
                "SUM(".repeat(n / 2),
                "+".repeat(n - n / 2),
                ")".repeat(n / 2)
            );
            assert_eq!(depth(&mixed), n32, "{mixed}");
        }
        let flat = format!("SUM({})", vec!["1"; 96].join(","));
        assert_eq!(depth(&flat), 1);
        assert_eq!(nesting_of(&"(".repeat(100_000)), MAX_NESTING + 1);
        assert_eq!(
            nesting_of(&format!("{}7", "-".repeat(100_000))),
            MAX_NESTING + 1
        );
        assert_eq!(
            nesting_of(&format!("1{}", "+1".repeat(100_000))),
            MAX_NESTING + 1
        );
        assert_eq!(nesting_of(&"{".repeat(100_000)), MAX_NESTING + 1);
    }

    #[test]
    fn nesting_binds_operators_as_the_parser_does() {
        // `@` and `#` take one primary; `:` takes one primary on its right.
        assert_eq!(depth("SUM((@A1):(A2))"), 4);
        assert_eq!(depth("SUM(@(A1:(A2)))"), 5);
        for n in [1u32, 61, 62, 63] {
            let p = |s: &str| {
                format!(
                    "SUM({s}:{}A2{})",
                    "(".repeat(n as usize),
                    ")".repeat(n as usize)
                )
            };
            assert_eq!(depth(&p("A1")), n + 2);
            assert_eq!(depth(&p("@A1")), n + 2);
        }
        assert_eq!(depth("@A1"), 1);
        assert_eq!(depth("-A1:B2"), 1);
        assert_eq!(depth("-A1:(B2)"), 3);
        assert_eq!(depth("-5%"), 2);
        assert_eq!(depth("-2^-2"), 2);
        // A space between references intersects them; elsewhere it is a space.
        assert_eq!(depth("A1:B2 B1:C3"), 1);
        assert_eq!(depth("A1:B2 B1:C3 C1"), 2);
        assert_eq!(depth("A1 +A2"), 1);
        assert_eq!(depth("SUM(A1, A2 )"), 1);
        // A union is one node, however many areas.
        assert_eq!(depth("SUM((A1,B1,C1))"), 3);
        assert_eq!(depth("TRUE()"), 1);
        assert_eq!(depth("Sheet1!Name(1)"), 1);
        assert_eq!(depth("LAMBDA([x],x)(1)"), 2);
        assert_eq!(depth("{1,-2;3,4}"), 0);
        // What IronCalc cannot parse is as deep as what it read first.
        assert_eq!(depth("SUM((1)"), 1);
        assert_eq!(depth("1+"), 0);
        let at64 = format!("SUM(@A1:{}A2{})", "(".repeat(62), ")".repeat(62));
        assert_eq!(nesting_of(&at64), 64);
        let at65 = format!("SUM(@A1:{}A2{})", "(".repeat(63), ")".repeat(63));
        assert_eq!(nesting_of(&at65), MAX_NESTING + 1);
    }

    #[test]
    fn classifies_names() {
        assert_eq!(required_tier("sum"), Some(0));
        assert_eq!(required_tier("_xlfn.XLOOKUP"), Some(1));
        assert_eq!(required_tier("_xlfn._xlws.FILTER"), Some(1));
        assert_eq!(required_tier("NPV"), Some(2));
        assert_eq!(required_tier("ODDFPRICE"), Some(2));
        assert_eq!(required_tier("LET"), Some(2));
        assert_eq!(required_tier("BESSELJ"), Some(3));
        assert_eq!(required_tier("NOW"), Some(3));
        assert_eq!(required_tier("NOSUCHFN"), None);
    }

    #[test]
    fn manifest_names_are_known() {
        for (name, _) in LOWER_TIERS {
            assert!(
                get_language("en").unwrap().functions.lookup(name).is_some(),
                "{name}"
            );
        }
    }

    #[test]
    fn signed_inputs_are_formulas_unless_numbers() {
        assert_eq!(formula_text("=1+2"), Some("1+2"));
        assert_eq!(formula_text("="), None);
        assert_eq!(formula_text("-ABS(-3)"), Some("-ABS(-3)"));
        assert_eq!(formula_text("+ABS(-3)"), Some("+ABS(-3)"));
        assert_eq!(formula_text("-2.5"), None);
        assert_eq!(formula_text("'=ABS(5)"), None);
        assert_eq!(formula_text(" =ABS(5)"), None);
    }

    #[test]
    fn calls_are_found_whatever_their_spelling() {
        let calls = |f: &str| {
            let tokens = tokens(f, LexerMode::A1);
            tokens
                .windows(2)
                .filter(|w| w[1] == TokenType::LeftParenthesis)
                .filter_map(|w| match &w[0] {
                    TokenType::Ident(n) => Some(n.to_uppercase()),
                    TokenType::Boolean(b) => Some(if *b { "TRUE" } else { "FALSE" }.into()),
                    _ => None,
                })
                .collect::<Vec<_>>()
        };
        for name in [
            "LOG10",
            "ATAN2",
            "DAYS360",
            "T.INV",
            "ERROR.TYPE",
            "TRUE",
            "FALSE",
            "BIN2DEC",
        ] {
            assert_eq!(
                calls(&format!("{name}(1)")),
                vec![name.to_string()],
                "{name}"
            );
        }
        assert!(calls("\"NPV(\"&A1").is_empty());
    }
}
