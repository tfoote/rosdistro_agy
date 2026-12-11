// Copyright 2026 Intrinsic Innovation LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

use anyhow::{Result, bail};
use quick_xml::Reader;
use quick_xml::escape::resolve_xml_entity;
use quick_xml::events::{BytesStart, Event};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PluginClassRecord {
    pub xml_path: String,
    pub library_path: Option<String>,
    pub name: String,
    #[serde(rename = "type")]
    pub class_type: String,
    pub base_class_type: String,
    pub description: String,
}

fn get_attr(e: &BytesStart<'_>, attr_name: &str) -> Result<Option<String>> {
    for attr in e.attributes() {
        let attr = attr?;
        if attr.key.as_ref() == attr_name {
            let val = attr.normalized_value(quick_xml::XmlVersion::Implicit1_0)?;
            return Ok(Some(val.into_owned()));
        }
    }
    Ok(None)
}

/// Parse a single pluginlib XML document (`<library>` root OR `<class_libraries><library>...</library></class_libraries>`).
pub fn parse_single_plugin_xml(xml_path: &str, xml_str: &str) -> Result<Vec<PluginClassRecord>> {
    let mut reader = Reader::from_str(xml_str);
    reader.config_mut().trim_text(false);

    let mut results = Vec::new();
    let mut stack: Vec<String> = Vec::new();
    let mut current_lib_path: Option<Option<String>> = None;
    let mut current_class: Option<PendingClass> = None;
    let mut in_description = false;
    let mut desc_buf = String::new();

    struct PendingClass {
        library_path: Option<String>,
        name: String,
        class_type: String,
        base_class_type: String,
        description: String,
    }

    loop {
        match reader.read_event() {
            Ok(Event::Start(e)) => {
                let tag = e.name().as_ref().to_string();
                let depth = stack.len();

                let is_library = tag == "library"
                    && (depth == 0 || (depth == 1 && stack[0] == "class_libraries"));
                let is_class = tag == "class" && current_lib_path.is_some();
                let is_desc = tag == "description" && current_class.is_some();

                if is_library {
                    let lib_path = get_attr(&e, "path")?
                        .map(|s| s.trim().to_string())
                        .filter(|s| !s.is_empty());
                    current_lib_path = Some(lib_path);
                } else if is_class {
                    let class_type = get_attr(&e, "type")?
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default();
                    let base_class_type = get_attr(&e, "base_class_type")?
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default();
                    let name = get_attr(&e, "name")?
                        .map(|s| s.trim().to_string())
                        .filter(|s| !s.is_empty())
                        .unwrap_or_else(|| class_type.clone());
                    current_class = Some(PendingClass {
                        library_path: current_lib_path.clone().flatten(),
                        name,
                        class_type,
                        base_class_type,
                        description: String::new(),
                    });
                } else if is_desc {
                    in_description = true;
                    desc_buf.clear();
                }

                stack.push(tag);
            }
            Ok(Event::Empty(e)) => {
                let tag = e.name().as_ref().to_string();
                if tag == "class" && current_lib_path.is_some() {
                    let class_type = get_attr(&e, "type")?
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default();
                    let base_class_type = get_attr(&e, "base_class_type")?
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default();
                    let name = get_attr(&e, "name")?
                        .map(|s| s.trim().to_string())
                        .filter(|s| !s.is_empty())
                        .unwrap_or_else(|| class_type.clone());
                    results.push(PluginClassRecord {
                        xml_path: xml_path.to_string(),
                        library_path: current_lib_path.clone().flatten(),
                        name,
                        class_type,
                        base_class_type,
                        description: String::new(),
                    });
                }
            }
            Ok(Event::Text(e)) => {
                if in_description {
                    desc_buf.push_str(&e.xml10_content());
                }
            }
            Ok(Event::CData(e)) => {
                if in_description {
                    desc_buf.push_str(&e.xml10_content());
                }
            }
            Ok(Event::GeneralRef(e)) => {
                if in_description {
                    if let Some(ch) = e.resolve_char_ref()? {
                        desc_buf.push(ch);
                    } else {
                        let ref_name = e.xml10_content();
                        if let Some(resolved) = resolve_xml_entity(&ref_name) {
                            desc_buf.push_str(resolved);
                        } else {
                            desc_buf.push('&');
                            desc_buf.push_str(&ref_name);
                            desc_buf.push(';');
                        }
                    }
                }
            }
            Ok(Event::End(e)) => {
                let end_tag = e.name().as_ref().to_string();
                let Some(top) = stack.pop() else {
                    bail!("unexpected closing tag </{end_tag}> in plugin XML '{xml_path}'");
                };
                if top != end_tag {
                    bail!(
                        "mismatched closing tag </{end_tag}> (expected </{top}>) in plugin XML '{xml_path}'"
                    );
                }

                if top == "description" && in_description {
                    in_description = false;
                    if let Some(cls) = current_class.as_mut() {
                        cls.description = desc_buf.split_whitespace().collect::<Vec<_>>().join(" ");
                    }
                    desc_buf.clear();
                } else if top == "class"
                    && let Some(cls) = current_class.take()
                {
                    results.push(PluginClassRecord {
                        xml_path: xml_path.to_string(),
                        library_path: cls.library_path,
                        name: cls.name,
                        class_type: cls.class_type,
                        base_class_type: cls.base_class_type,
                        description: cls.description,
                    });
                } else if top == "library" {
                    current_lib_path = None;
                }
            }
            Ok(Event::Eof) => {
                if !stack.is_empty() {
                    bail!(
                        "unclosed XML element(s) {:?} in plugin XML '{xml_path}'",
                        stack
                    );
                }
                break;
            }
            Err(err) => {
                bail!(
                    "XML parse error in plugin XML '{xml_path}' at byte {}: {err}",
                    reader.error_position()
                );
            }
            _ => {}
        }
    }

    Ok(results)
}

/// Parse all non-null entries in a package's `plugin_definitions` map per contract §3.4.
/// Malformed XML files emit a warning to `stderr` and are skipped without failing ingestion.
pub fn parse_plugin_definitions(
    plugin_defs: Option<&Map<String, Value>>,
    pkg_name: &str,
) -> Vec<PluginClassRecord> {
    let Some(map) = plugin_defs else {
        return Vec::new();
    };

    let mut entries: Vec<(&str, &str)> = map
        .iter()
        .filter_map(|(k, v)| {
            let s = v.as_str()?;
            if s.trim().is_empty() {
                None
            } else {
                Some((k.as_str(), s))
            }
        })
        .collect();
    entries.sort_by_key(|(k, _)| *k);

    let mut classes = Vec::new();
    for (xml_path, xml_str) in entries {
        match parse_single_plugin_xml(xml_path, xml_str) {
            Ok(mut parsed) => classes.append(&mut parsed),
            Err(err) => {
                tracing::warn!(
                    package = pkg_name,
                    xml_path = xml_path,
                    error = %err,
                    "skipping malformed pluginlib XML in plugin_definitions"
                );
            }
        }
    }

    classes.sort_by(|a, b| {
        a.xml_path
            .cmp(&b.xml_path)
            .then_with(|| a.base_class_type.cmp(&b.base_class_type))
            .then_with(|| a.name.cmp(&b.name))
            .then_with(|| a.class_type.cmp(&b.class_type))
    });

    classes
}
