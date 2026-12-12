use std::collections::HashMap;
use std::io::{BufReader, Read};

use super::xml::{string_text, XmlNode};

use crate::error::XlsxError;

/// The workbook's shared strings while its sheets are read: the list, and an
/// index from each string to its first position in it. Inline-string and
/// formula-string (`t="str"`) cells look their text up here; a linear search
/// of the list per cell made such workbooks quadratic to load.
pub(crate) struct SharedStringTable {
    strings: Vec<String>,
    index: HashMap<String, i32>,
}

impl SharedStringTable {
    pub(crate) fn new(strings: Vec<String>) -> SharedStringTable {
        let mut index = HashMap::with_capacity(strings.len());
        for (i, s) in strings.iter().enumerate() {
            // The first occurrence wins, as a search of the list would find it.
            index.entry(s.clone()).or_insert(i as i32);
        }
        SharedStringTable { strings, index }
    }

    /// The position of `s` in the list, appending it if it is not there yet.
    pub(crate) fn index_of(&mut self, s: &str) -> i32 {
        if let Some(i) = self.index.get(s) {
            return *i;
        }
        let i = self.strings.len() as i32;
        self.strings.push(s.to_string());
        self.index.insert(s.to_string(), i);
        i
    }

    pub(crate) fn into_strings(self) -> Vec<String> {
        self.strings
    }
}

/// Reads the list of shared strings in an Excel workbook
/// Note than in IronCalc we lose _internal_ styling of a string
/// See Section 18.4
pub(crate) fn read_shared_strings<R: Read + std::io::Seek>(
    archive: &mut zip::read::ZipArchive<R>,
) -> Result<Vec<String>, XlsxError> {
    match archive.by_name("xl/sharedStrings.xml") {
        Ok(file) => read_shared_strings_from_xml(XmlNode::parse(BufReader::new(file))?),
        Err(_e) => Ok(Vec::new()),
    }
}

#[cfg(test)]
fn read_shared_strings_from_string(text: &str) -> Result<Vec<String>, XlsxError> {
    read_shared_strings_from_xml(XmlNode::parse(text.as_bytes())?)
}

fn read_shared_strings_from_xml(doc: XmlNode) -> Result<Vec<String>, XlsxError> {
    let mut shared_strings = Vec::new();
    push_strings(&doc, false, &mut shared_strings);
    Ok(shared_strings)
}

/// Appends the string of each `<si>` at or under `node` to `strings`, in
/// document order. `preserve_space` is what `xml:space` says around `node`.
fn push_strings(node: &XmlNode, preserve_space: bool, strings: &mut Vec<String>) {
    let preserve_space = node.preserves_space(preserve_space);
    if node.has_tag_name("si") {
        let mut text = String::new();
        push_text(node, preserve_space, &mut text);
        strings.push(text);
        return;
    }
    for child in node.children() {
        push_strings(child, preserve_space, strings);
    }
}

/// Appends the text of each `<t>` at or under `node` to `text`, in document
/// order: the plain text of a string, or each run of a rich-text one.
fn push_text(node: &XmlNode, preserve_space: bool, text: &mut String) {
    let preserve_space = node.preserves_space(preserve_space);
    if node.has_tag_name("t") {
        let t = string_text(node.text().unwrap_or(""), preserve_space);
        text.push_str(&decode_xlsx_escapes(t));
        return;
    }
    for child in node.children() {
        push_text(child, preserve_space, text);
    }
}

fn escaped_unit(s: &str) -> Option<u16> {
    let hex = s.get(..7)?.strip_prefix("_x")?.strip_suffix('_')?;
    if !hex.as_bytes().iter().all(u8::is_ascii_hexdigit) {
        return None;
    }
    u16::from_str_radix(hex, 16).ok()
}

/// Decode once, left to right. A lone surrogate has no Unicode scalar; keep
/// its original spelling rather than deleting it or inserting a replacement.
pub(crate) fn decode_xlsx_escapes(mut s: &str) -> String {
    let mut result = String::with_capacity(s.len());
    while let Some(i) = s.find("_x") {
        result.push_str(&s[..i]);
        s = &s[i..];
        if let Some(unit) = escaped_unit(s) {
            if let Some(c) = char::from_u32(unit.into()) {
                result.push(c);
                s = &s[7..];
                continue;
            }
            if let Some(next) = escaped_unit(&s[7..]) {
                if let Some(Ok(c)) = char::decode_utf16([unit, next]).next() {
                    result.push(c);
                    s = &s[14..];
                    continue;
                }
            }
            result.push_str(&s[..7]);
            s = &s[7..];
        } else {
            result.push_str("_x");
            s = &s[2..];
        }
    }
    result.push_str(s);
    result
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;

    #[test]
    fn test_shared_strings() {
        let xml_string = r#"
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="3" uniqueCount="3">
    <si>
        <t>A string</t>
    </si>
    <si>
        <t>A second String</t>
    </si>
    <si>
        <r>
            <t>Hello</t>
        </r>
            <r>
            <rPr>
                <b/>
                <sz val="11"/>
                <color rgb="FFFF0000"/>
                <rFont val="Inter"/>
                <family val="2"/>
                <scheme val="minor"/>
            </rPr>
            <t xml:space="preserve"> World</t>
        </r>
    </si>
</sst>"#;
        let shared_strings = read_shared_strings_from_string(xml_string.trim()).unwrap();
        assert_eq!(
            shared_strings,
            [
                "A string".to_string(),
                "A second String".to_string(),
                "Hello World".to_string()
            ]
        );
    }

    #[test]
    fn test_decode_xlsx_escapes_control_chars() {
        assert_eq!(decode_xlsx_escapes("_x0001_"), "\x01");
        assert_eq!(decode_xlsx_escapes("_x001F_"), "\x1F");
        assert_eq!(decode_xlsx_escapes("_x000B_"), "\x0B");
        assert_eq!(decode_xlsx_escapes("hello_x0001_world"), "hello\x01world");
    }

    #[test]
    fn test_decode_xlsx_escapes_literal_underscore() {
        // _x005F_ decodes to underscore; the rest is literal
        assert_eq!(decode_xlsx_escapes("_x005F_x0001_"), "_x0001_");
        assert_eq!(decode_xlsx_escapes("_x005F_x005F_"), "_x005F_");
    }

    #[test]
    fn test_decode_xlsx_escapes_non_patterns() {
        // Strings that look similar but are not valid _xHHHH_ patterns
        assert_eq!(decode_xlsx_escapes("_xGGGG_"), "_xGGGG_"); // non-hex digits
        assert_eq!(decode_xlsx_escapes("_x001"), "_x001"); // too short
        assert_eq!(decode_xlsx_escapes("_x00001_"), "_x00001_"); // 5 hex digits
        assert_eq!(decode_xlsx_escapes("plain text"), "plain text");
        assert_eq!(decode_xlsx_escapes("_hello"), "_hello");
    }

    #[test]
    fn test_decode_xlsx_escapes_nul() {
        assert_eq!(decode_xlsx_escapes("_x0000_"), "\x00");
    }

    #[test]
    fn escaped_utf16_is_decoded_only_for_complete_scalars() {
        assert_eq!(decode_xlsx_escapes("_xD83D__xDE80_"), "🚀");
        assert_eq!(
            decode_xlsx_escapes("_xd800__x0041__xDC00_"),
            "_xd800_A_xDC00_"
        );
        assert_eq!(
            decode_xlsx_escapes("_x005F_xD83D__xDE80_"),
            "_xD83D__xDE80_"
        );
    }
}

#[cfg(test)]
mod table_tests {
    use super::SharedStringTable;

    #[test]
    fn finds_the_first_occurrence_and_appends_new_strings() {
        let mut table =
            SharedStringTable::new(vec!["a".to_string(), "b".to_string(), "a".to_string()]);
        assert_eq!(table.index_of("a"), 0);
        assert_eq!(table.index_of("b"), 1);
        assert_eq!(table.index_of("c"), 3);
        assert_eq!(table.index_of("c"), 3);
        assert_eq!(table.into_strings(), ["a", "b", "a", "c"]);
    }
}
