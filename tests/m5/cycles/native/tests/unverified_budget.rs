use engine_core::{Edit, Workbook};
use serde_json::{json, Value};

fn load(book: &mut Workbook, sheet: u32, name: &str) {
    let mut ops = vec![Edit::AddSheet {
        sheet_id: sheet,
        name: name.into(),
    }];
    for (row, col, input) in [
        (4, 1, "Unités"),
        (4, 2, "5"),
        (7, 1, "Net"),
        (7, 2, "=B4*3"),
    ] {
        ops.push(Edit::Set {
            sheet_id: sheet,
            row,
            col,
            input: input.into(),
        });
    }
    book.apply_batch(ops, 1000, 11).unwrap();
}

#[test]
fn byte_bound_admits_equality_and_refusal_preserves_only_previous_handles() {
    let mut book = Workbook::new().unwrap();
    load(&mut book, 73, "Nord");
    let old = book.describe_model(usize::MAX).unwrap();
    assert!(old.len() > old.chars().count());
    assert_eq!(book.describe_model(old.len()).unwrap(), old);
    load(&mut book, 9, "Sud");

    let mut control = Workbook::new().unwrap();
    load(&mut control, 73, "Nord");
    load(&mut control, 9, "Sud");
    let bytes = control.describe_model(usize::MAX).unwrap().len();
    let budget = bytes - 1;
    let err = book.describe_model(budget).unwrap_err();

    let patch = |sheet| json!([["p", sheet, "Unités", "6"]]).to_string();
    assert!(book.apply_semantic_patch(&patch("Sud"), 2000, 22).is_err());
    book.apply_semantic_patch(&patch("Nord"), 2000, 22).unwrap();
    assert_eq!(book.cell_input(73, 4, 2).unwrap().as_deref(), Some("6"));
    assert_eq!(
        serde_json::from_str::<Value>(&err).unwrap(),
        json!({"code":"BudgetUnverified","budget":budget,"upper_bound_bytes":bytes})
    );
}
