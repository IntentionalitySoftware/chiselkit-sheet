//! The table parts (`xl/tables/tableN.xml`) of the workbook.
//!
//! A table is written with what the import reads back: its name, range, header
//! and totals rows, columns and whether its autofilter filters. The filter
//! criteria are not kept on import, so a filtering table is written with an
//! empty `<filterColumn>`: the rows it hides stay hidden (`<row hidden="1">`)
//! and are still filtered rows for SUBTOTAL when the file is read again.

use ironcalc_base::{
    expressions::utils::{number_to_column, parse_reference_a1},
    types::{Table, Workbook},
};

use super::{escape::escape_xml_only, xml_constants::XML_DECLARATION};

/// The tables of each worksheet, by worksheet index, with their part number
/// (`tableN.xml`, also the table `id`): numbered from 1 in sheet order, and by
/// name within a sheet.
pub(crate) fn tables_by_sheet(workbook: &Workbook) -> Vec<Vec<(u32, &Table)>> {
    let mut tables: Vec<&Table> = workbook.tables.values().collect();
    tables.sort_by(|a, b| a.name.cmp(&b.name));
    let mut next = 0;
    workbook
        .worksheets
        .iter()
        .map(|worksheet| {
            tables
                .iter()
                .filter(|table| table.sheet_name == worksheet.name)
                .map(|table| {
                    next += 1;
                    (next, *table)
                })
                .collect()
        })
        .collect()
}

/// The range of the autofilter: the table without its totals row.
fn auto_filter_reference(table: &Table) -> String {
    if table.totals_row_count == 0 {
        return table.reference.clone();
    }
    let parsed = table
        .reference
        .split_once(':')
        .and_then(|(start, end)| Some((start, parse_reference_a1(end)?)));
    match parsed {
        Some((start, end)) => {
            let row = end.row - table.totals_row_count as i32;
            match number_to_column(end.column) {
                Some(column) => format!("{start}:{column}{row}"),
                None => table.reference.clone(),
            }
        }
        None => table.reference.clone(),
    }
}

pub(crate) fn get_table_xml(id: u32, table: &Table) -> String {
    let name = escape_xml_only(&table.name);
    let display_name = escape_xml_only(&table.display_name);
    let reference = escape_xml_only(&table.reference);
    let header_row = if table.header_row_count == 1 {
        String::new()
    } else {
        format!(" headerRowCount=\"{}\"", table.header_row_count)
    };
    let totals_row = if table.totals_row_count == 0 {
        " totalsRowShown=\"0\"".to_string()
    } else {
        format!(" totalsRowCount=\"{}\"", table.totals_row_count)
    };
    // A table without a header row has no autofilter
    let auto_filter = if table.header_row_count == 0 {
        String::new()
    } else {
        let filter_ref = escape_xml_only(&auto_filter_reference(table)).into_owned();
        if table.has_filters {
            format!("<autoFilter ref=\"{filter_ref}\"><filterColumn colId=\"0\"/></autoFilter>")
        } else {
            format!("<autoFilter ref=\"{filter_ref}\"/>")
        }
    };
    let columns: String = table
        .columns
        .iter()
        .map(|column| {
            format!(
                "<tableColumn id=\"{}\" name=\"{}\"/>",
                column.id,
                escape_xml_only(&column.name)
            )
        })
        .collect();
    let style_info = match &table.style_info.name {
        Some(style) => {
            let info = &table.style_info;
            format!(
                "<tableStyleInfo name=\"{}\" showFirstColumn=\"{}\" showLastColumn=\"{}\" showRowStripes=\"{}\" showColumnStripes=\"{}\"/>",
                escape_xml_only(style),
                u8::from(info.show_first_column),
                u8::from(info.show_last_column),
                u8::from(info.show_row_stripes),
                u8::from(info.show_column_stripes),
            )
        }
        None => String::new(),
    };
    format!(
        "{XML_DECLARATION}\n\
<table xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" id=\"{id}\" name=\"{name}\" displayName=\"{display_name}\" ref=\"{reference}\"{header_row}{totals_row}>\
{auto_filter}<tableColumns count=\"{}\">{columns}</tableColumns>{style_info}</table>",
        table.columns.len()
    )
}
