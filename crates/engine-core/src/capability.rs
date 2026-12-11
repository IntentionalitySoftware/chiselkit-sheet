//! Write-time admission of formulas (Milestone 5).
//!
//! Before IronCalc's recursive parser or evaluator sees a formula, engine-core
//! checks it twice, on the lexer's tokens only:
//!
//! * its syntactic nesting is at most [`MAX_NESTING`]: atoms are 0, and a
//!   call, an explicit group, a unary operator or a binary operator adds one
//!   to its deepest operand;
//! * every function it calls, on any branch, is installed in this build's
//!   tier. The tiers come from the workspace manifest `tiers.toml`.
//!
//! Unknown names are not rejected: IronCalc evaluates them to `#NAME?`.

use engine_base::expressions::lexer::util::get_tokens;
use engine_base::expressions::token::TokenType;
use engine_base::language::get_language;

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
    let tokens: Vec<TokenType> = get_tokens(formula).into_iter().map(|t| t.token).collect();
    let depth = nesting(&tokens);
    if depth > MAX_NESTING {
        return Err(format!(
            "FormulaNestingExceeded {{ depth: {depth}, limit: {MAX_NESTING} }} at {}",
            at()
        ));
    }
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

/// The syntactic nesting of `formula` (without its leading `=`).
pub fn nesting_of(formula: &str) -> u32 {
    let tokens: Vec<TokenType> = get_tokens(formula).into_iter().map(|t| t.token).collect();
    nesting(&tokens)
}

#[derive(Clone, Copy, PartialEq)]
enum Op {
    /// A binary operator of this precedence (higher binds tighter).
    Binary(u8),
    /// A prefix operator.
    Prefix,
    /// An open call: the deepest argument finished so far.
    Call(u32),
    /// An open group.
    Group,
}

const UNION: u8 = 1;
const PREFIX: u8 = 7;
const INTERSECTION: u8 = 8;
const RANGE: u8 = 9;

/// The syntactic nesting depth of a token stream, by precedence climbing
/// with explicit stacks (no recursion). Unbalanced input is closed at the end.
fn nesting(tokens: &[TokenType]) -> u32 {
    let mut operands: Vec<u32> = Vec::new();
    let mut ops: Vec<Op> = Vec::new();
    let mut max = 0u32;
    // Whether the previous token ended an operand.
    let mut after_operand = false;

    fn pop(operands: &mut Vec<u32>) -> u32 {
        operands.pop().unwrap_or(0)
    }
    fn apply(op: Op, operands: &mut Vec<u32>) {
        match op {
            Op::Binary(_) => {
                let r = pop(operands);
                let l = pop(operands);
                operands.push(l.max(r) + 1);
            }
            Op::Prefix => {
                let d = pop(operands);
                operands.push(d + 1);
            }
            Op::Call(_) | Op::Group => {}
        }
    }
    fn reduce(ops: &mut Vec<Op>, operands: &mut Vec<u32>, precedence: u8) {
        while let Some(&op) = ops.last() {
            let tighter = match op {
                Op::Binary(p) => p >= precedence,
                Op::Prefix => PREFIX >= precedence,
                Op::Call(_) | Op::Group => false,
            };
            if !tighter {
                break;
            }
            ops.pop();
            apply(op, operands);
        }
    }
    fn binary(ops: &mut Vec<Op>, operands: &mut Vec<u32>, precedence: u8) {
        reduce(ops, operands, precedence);
        ops.push(Op::Binary(precedence));
    }

    let mut i = 0;
    while i < tokens.len() {
        let next_is_paren = tokens.get(i + 1) == Some(&TokenType::LeftParenthesis);
        match &tokens[i] {
            TokenType::EOF => break,
            TokenType::Ident(_) | TokenType::QualifiedIdent { .. } | TokenType::Boolean(_)
                if next_is_paren =>
            {
                if after_operand {
                    binary(&mut ops, &mut operands, INTERSECTION);
                }
                ops.push(Op::Call(0));
                i += 1;
            }
            TokenType::LeftParenthesis => {
                if after_operand {
                    // A call of what precedes it: `LAMBDA(x,x)(2)`.
                    let callee = pop(&mut operands);
                    ops.push(Op::Call(callee));
                } else {
                    ops.push(Op::Group);
                }
            }
            TokenType::RightParenthesis => {
                reduce(&mut ops, &mut operands, 0);
                match ops.pop() {
                    Some(Op::Call(deepest)) => {
                        let last = if after_operand { pop(&mut operands) } else { 0 };
                        operands.push(deepest.max(last) + 1);
                    }
                    Some(Op::Group) => {
                        let d = pop(&mut operands);
                        operands.push(d + 1);
                    }
                    _ => {}
                }
            }
            TokenType::Comma | TokenType::Semicolon => {
                reduce(&mut ops, &mut operands, UNION + 1);
                if let Some(Op::Call(deepest)) = ops.last_mut() {
                    let arg = if after_operand { pop(&mut operands) } else { 0 };
                    *deepest = (*deepest).max(arg);
                } else {
                    binary(&mut ops, &mut operands, UNION);
                }
            }
            TokenType::LeftBrace => {
                // An array constant holds constants only: one atom.
                let mut open = 0usize;
                while i < tokens.len() {
                    match tokens[i] {
                        TokenType::LeftBrace => open += 1,
                        TokenType::RightBrace => {
                            open -= 1;
                            if open == 0 {
                                break;
                            }
                        }
                        _ => {}
                    }
                    i += 1;
                }
                if after_operand {
                    binary(&mut ops, &mut operands, INTERSECTION);
                }
                operands.push(0);
            }
            TokenType::Addition(_) | TokenType::At if !after_operand => ops.push(Op::Prefix),
            TokenType::Compare(_) => binary(&mut ops, &mut operands, 2),
            TokenType::And => binary(&mut ops, &mut operands, 3),
            TokenType::Addition(_) => binary(&mut ops, &mut operands, 4),
            TokenType::Product(_) => binary(&mut ops, &mut operands, 5),
            TokenType::Power => binary(&mut ops, &mut operands, 6),
            TokenType::Colon => binary(&mut ops, &mut operands, RANGE),
            TokenType::Percent | TokenType::Spill => {
                let d = pop(&mut operands);
                operands.push(d + 1);
            }
            _ => {
                // An atom. One that directly follows another operand is the
                // intersection operator between them.
                if after_operand {
                    binary(&mut ops, &mut operands, INTERSECTION);
                }
                operands.push(0);
            }
        }
        // Whether the token just consumed ends an operand.
        after_operand = !matches!(
            tokens[i],
            TokenType::LeftParenthesis
                | TokenType::Comma
                | TokenType::Semicolon
                | TokenType::Addition(_)
                | TokenType::At
                | TokenType::Compare(_)
                | TokenType::And
                | TokenType::Product(_)
                | TokenType::Power
                | TokenType::Colon
        );
        if let Some(depth) = operands.last() {
            max = max.max(*depth);
        }
        i += 1;
    }
    reduce(&mut ops, &mut operands, 0);
    while let Some(op) = ops.pop() {
        match op {
            Op::Call(deepest) => {
                let last = pop(&mut operands);
                operands.push(deepest.max(last) + 1);
            }
            Op::Group => {
                let d = pop(&mut operands);
                operands.push(d + 1);
            }
            op => apply(op, &mut operands),
        }
        reduce(&mut ops, &mut operands, 0);
    }
    operands.into_iter().fold(max, u32::max)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn depth(formula: &str) -> u32 {
        let tokens: Vec<TokenType> = get_tokens(formula).into_iter().map(|t| t.token).collect();
        nesting(&tokens)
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
            assert_eq!(depth(&format!("{}7{}", "SUM(".repeat(n), ")".repeat(n))), n32);
            assert_eq!(depth(&format!("{}7{}", "(".repeat(n), ")".repeat(n))), n32);
            assert_eq!(depth(&format!("{}7", "-".repeat(n))), n32);
            assert_eq!(depth(&format!("7{}", "+0".repeat(n))), n32);
            let mixed = format!("{}{}7{}", "SUM(".repeat(n / 2), "+".repeat(n - n / 2), ")".repeat(n / 2));
            assert_eq!(depth(&mixed), n32, "{mixed}");
        }
        let flat = format!("SUM({})", vec!["1"; 96].join(","));
        assert_eq!(depth(&flat), 1);
        assert_eq!(depth(&"(".repeat(500)), 500);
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
            let tokens: Vec<TokenType> = get_tokens(f).into_iter().map(|t| t.token).collect();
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
        for name in ["LOG10", "ATAN2", "DAYS360", "T.INV", "ERROR.TYPE", "TRUE", "FALSE", "BIN2DEC"] {
            assert_eq!(calls(&format!("{name}(1)")), vec![name.to_string()], "{name}");
        }
        assert!(calls("\"NPV(\"&A1").is_empty());
    }
}
