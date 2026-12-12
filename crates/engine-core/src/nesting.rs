//! Formula nesting (Milestone 5), measured on the grammar IronCalc parses.
//!
//! The depth of a formula is the depth of its syntax tree: atoms (numbers,
//! text, errors, references, names, array constants) are 0, and a call, an
//! explicit group, a unary operator or a binary operator adds one to its
//! deepest operand. A wide argument list is not a deep one.
//!
//! The walk drives IronCalc's own lexer through the same productions as its
//! recursive-descent parser (`expressions/parser`), so operator binding is
//! the parser's: `@` and the spill `#` bind to one primary, `:` takes one
//! primary on its right, unary signs bind tighter than `^`, and a space
//! between references is the intersection operator. The walk only recurses
//! where the tree gains a level, so it stops as soon as a formula is deeper
//! than the limit: no input can exhaust its stack.

use engine_base::expressions::lexer::{Lexer, LexerMode};
use engine_base::expressions::token::{Error, TokenType};
use engine_base::language::get_language;
use engine_base::locale::get_locale;

/// What the walk stopped on.
enum Stop {
    /// Deeper than the limit it was given.
    Deep,
    /// Not a formula IronCalc parses; it stores the parse error instead.
    Syntax,
}

/// A parsed operand: its depth, and whether IronCalc reads it as a
/// reference (only a reference takes part in the space intersection).
#[derive(Clone, Copy)]
struct Operand {
    depth: u32,
    reference: bool,
}

const ATOM: Operand = Operand {
    depth: 0,
    reference: false,
};

fn reference(depth: u32) -> Operand {
    Operand {
        depth,
        reference: true,
    }
}

type Walk = Result<Operand, Stop>;

struct Nesting<'a> {
    lexer: Lexer<'a>,
    /// Depths above this stop the walk.
    limit: u32,
    /// The deepest complete operand so far.
    deepest: u32,
    /// Constructs (groups, calls, array constants) open around the
    /// current point: how deep the walk itself has recursed.
    open: u32,
}

/// The syntactic depth of `formula` (without its leading `=`) written in
/// `mode`, or
/// `limit + 1` if it is deeper than `limit`. A formula IronCalc does not
/// parse counts as deep as what was read before the error.
pub fn depth(formula: &str, mode: LexerMode, limit: u32) -> u32 {
    let (Ok(locale), Ok(language)) = (get_locale("en"), get_language("en")) else {
        return limit + 1;
    };
    let mut walk = Nesting {
        lexer: Lexer::new(formula, mode, locale, language),
        limit,
        deepest: 0,
        open: 0,
    };
    match walk.formula() {
        Ok(top) => top,
        Err(Stop::Syntax) => walk.deepest,
        Err(Stop::Deep) => limit + 1,
    }
}

impl Nesting<'_> {
    /// An operator node over operands of depth `below`.
    fn node(&mut self, below: u32, is_reference: bool) -> Walk {
        let depth = below + 1;
        if depth > self.limit {
            return Err(Stop::Deep);
        }
        self.deepest = self.deepest.max(depth);
        Ok(Operand {
            depth,
            reference: is_reference,
        })
    }

    fn expect(&mut self, token: TokenType) -> Result<(), Stop> {
        if std::mem::discriminant(&self.lexer.next_token()) == std::mem::discriminant(&token) {
            Ok(())
        } else {
            Err(Stop::Syntax)
        }
    }

    /// `Parser::parse_formula`: an expression, a top-level union, the end.
    fn formula(&mut self) -> Result<u32, Stop> {
        let first = self.expr()?;
        let top = self.union(first)?;
        self.expect(TokenType::EOF)?;
        Ok(top.depth)
    }

    /// `parse_union`: areas separated by commas form one node.
    fn union(&mut self, first: Operand) -> Walk {
        if self.lexer.peek_token() != TokenType::Comma {
            return Ok(first);
        }
        let mut below = first.depth;
        while self.lexer.peek_token() == TokenType::Comma {
            self.lexer.advance_token();
            below = below.max(self.expr()?.depth);
        }
        self.node(below, true)
    }

    /// A left-associative chain of one binary operator over `operand`.
    fn chain(
        &mut self,
        operand: fn(&mut Self) -> Walk,
        is_operator: fn(&TokenType) -> bool,
    ) -> Walk {
        let mut left = operand(self)?;
        while is_operator(&self.lexer.peek_token()) {
            self.lexer.advance_token();
            let right = operand(self)?;
            left = self.node(left.depth.max(right.depth), false)?;
        }
        Ok(left)
    }

    /// `parse_expr`: comparisons.
    fn expr(&mut self) -> Walk {
        self.chain(Self::concat, |t| matches!(t, TokenType::Compare(_)))
    }

    /// `parse_concat`: `&`.
    fn concat(&mut self) -> Walk {
        self.chain(Self::term, |t| *t == TokenType::And)
    }

    /// `parse_term`: binary `+` and `-`.
    fn term(&mut self) -> Walk {
        self.chain(Self::factor, |t| matches!(t, TokenType::Addition(_)))
    }

    /// `parse_factor`: `*` and `/`.
    fn factor(&mut self) -> Walk {
        self.chain(Self::prod, |t| matches!(t, TokenType::Product(_)))
    }

    /// `parse_prod`: `^`.
    fn prod(&mut self) -> Walk {
        self.chain(Self::power, |t| *t == TokenType::Power)
    }

    /// `parse_power`: leading signs, an intersection, trailing `%`.
    fn power(&mut self) -> Walk {
        let mut signs = 0;
        while let TokenType::Addition(_) = self.lexer.peek_token() {
            self.lexer.advance_token();
            signs += 1;
        }
        let mut operand = self.intersection()?;
        for _ in 0..signs {
            operand = self.node(operand.depth, false)?;
        }
        while self.lexer.peek_token() == TokenType::Percent {
            self.lexer.advance_token();
            operand = self.node(operand.depth, false)?;
        }
        Ok(operand)
    }

    /// `parse_intersection`: references separated by a space.
    fn intersection(&mut self) -> Walk {
        let mut left = self.range()?;
        while left.reference && self.lexer.has_whitespace_ahead() {
            if !matches!(
                self.lexer.peek_token(),
                TokenType::Reference { .. }
                    | TokenType::Range { .. }
                    | TokenType::StructuredReference { .. }
                    | TokenType::Ident(_)
                    | TokenType::QualifiedIdent { .. }
                    | TokenType::LeftParenthesis
                    | TokenType::Error(Error::REF)
            ) {
                break;
            }
            let right = self.range()?;
            left = self.node(left.depth.max(right.depth), true)?;
        }
        Ok(left)
    }

    /// `parse_range`: one `:` with a primary on its right.
    fn range(&mut self) -> Walk {
        let left = self.implicit()?;
        if self.lexer.peek_token() != TokenType::Colon {
            return Ok(left);
        }
        self.lexer.advance_token();
        let right = self.primary()?;
        self.node(left.depth.max(right.depth), true)
    }

    /// `parse_implicit`: `@` before a primary, `#` after one.
    fn implicit(&mut self) -> Walk {
        if self.lexer.peek_token() == TokenType::At {
            self.lexer.advance_token();
            let operand = self.primary()?;
            return self.node(operand.depth, false);
        }
        let operand = self.primary()?;
        if self.lexer.peek_token() == TokenType::Spill {
            self.lexer.advance_token();
            return self.node(operand.depth, true);
        }
        Ok(operand)
    }

    /// `parse_primary`.
    fn primary(&mut self) -> Walk {
        match self.lexer.next_token() {
            TokenType::LeftParenthesis => {
                // An explicit group: one level over what it encloses.
                self.enter(0)?;
                let inner = self.expr()?;
                let inner = self.union(inner)?;
                self.expect(TokenType::RightParenthesis)?;
                self.leave();
                self.node(inner.depth, inner.reference)
            }
            TokenType::LeftBrace => {
                // An array constant is one atom, whatever its elements.
                // Its elements are constants; the walk still bounds how far
                // a malformed one can make it recurse.
                self.enter(1)?;
                loop {
                    self.expr()?;
                    if !matches!(
                        self.lexer.peek_token(),
                        TokenType::Comma | TokenType::Semicolon
                    ) {
                        break;
                    }
                    self.lexer.advance_token();
                }
                self.expect(TokenType::RightBrace)?;
                self.leave();
                Ok(ATOM)
            }
            TokenType::Number(_) | TokenType::String(_) => Ok(ATOM),
            TokenType::Error(kind) => Ok(Operand {
                depth: 0,
                reference: kind == Error::REF,
            }),
            TokenType::Reference { .. }
            | TokenType::Range { .. }
            | TokenType::StructuredReference { .. } => Ok(reference(0)),
            TokenType::Ident(name) => {
                if self.lexer.peek_token() != TokenType::LeftParenthesis {
                    // A defined name, table name or LAMBDA/LET variable.
                    return Ok(reference(0));
                }
                self.lexer.advance_token();
                if name == "_xlfn.LAMBDA" || name.to_uppercase() == "LAMBDA" {
                    return self.lambda();
                }
                let below = self.arguments()?;
                self.expect(TokenType::RightParenthesis)?;
                self.node(below, call_returns_reference(&name))
            }
            TokenType::QualifiedIdent { .. } => {
                if self.lexer.peek_token() != TokenType::LeftParenthesis {
                    return Ok(reference(0));
                }
                self.lexer.advance_token();
                let below = self.arguments()?;
                self.expect(TokenType::RightParenthesis)?;
                self.node(below, false)
            }
            TokenType::Boolean(_) => {
                if self.lexer.peek_token() != TokenType::LeftParenthesis {
                    return Ok(ATOM);
                }
                self.lexer.advance_token();
                let below = self.arguments()?;
                self.expect(TokenType::RightParenthesis)?;
                self.node(below, false)
            }
            _ => Err(Stop::Syntax),
        }
    }

    /// Opens a construct whose node is one level above everything inside
    /// it (an array constant, an atom, gets `slack` 1). With more than
    /// `limit` of them open, whatever they enclose is too deep.
    fn enter(&mut self, slack: u32) -> Result<(), Stop> {
        self.open += 1;
        if self.open > self.limit + slack {
            return Err(Stop::Deep);
        }
        Ok(())
    }

    fn leave(&mut self) {
        self.open -= 1;
    }

    /// The arguments of a call after its `(`, up to (not including) the
    /// `)`: the depth of the deepest one (`parse_function_args`).
    fn arguments(&mut self) -> Result<u32, Stop> {
        self.enter(0)?;
        let mut deepest = 0;
        if self.lexer.peek_token() == TokenType::RightParenthesis {
            self.leave();
            return Ok(0);
        }
        if self.lexer.peek_token() != TokenType::Comma {
            deepest = self.expr()?.depth;
        }
        while self.lexer.peek_token() == TokenType::Comma {
            self.lexer.advance_token();
            match self.lexer.peek_token() {
                TokenType::Comma => {}
                TokenType::RightParenthesis => break,
                _ => deepest = deepest.max(self.expr()?.depth),
            }
        }
        self.leave();
        Ok(deepest)
    }

    /// `parse_lambda` after `LAMBDA(`: parameters and body, then an
    /// optional immediate call.
    fn lambda(&mut self) -> Walk {
        if self.lexer.peek_token() == TokenType::RightParenthesis {
            return Err(Stop::Syntax);
        }
        self.enter(0)?;
        let mut deepest = 0;
        loop {
            let optional = self.lexer.peek_token() == TokenType::LeftBracket;
            if optional {
                self.lexer.advance_token();
            }
            deepest = deepest.max(self.expr()?.depth);
            if optional {
                self.expect(TokenType::RightBracket)?;
            }
            match self.lexer.next_token() {
                TokenType::Comma => {}
                TokenType::RightParenthesis => break,
                _ => return Err(Stop::Syntax),
            }
        }
        self.leave();
        let definition = self.node(deepest, false)?;
        if self.lexer.peek_token() != TokenType::LeftParenthesis {
            return Ok(definition);
        }
        self.lexer.advance_token();
        let arguments = self.arguments()?;
        self.expect(TokenType::RightParenthesis)?;
        self.node(definition.depth.max(arguments), false)
    }
}

/// Whether IronCalc reads a call to `name` as a reference (INDIRECT, OFFSET,
/// INDEX and `_xlfn.ANCHORARRAY`).
fn call_returns_reference(name: &str) -> bool {
    if name == "_xlfn.ANCHORARRAY" {
        return true;
    }
    if name.starts_with("_xludf.") || name == "_xlfn.SINGLE" {
        return false;
    }
    let upper = name.to_uppercase();
    let bare = upper
        .trim_start_matches("_XLFN._XLWS.")
        .trim_start_matches("_XLFN.");
    matches!(bare, "INDIRECT" | "OFFSET" | "INDEX")
}
