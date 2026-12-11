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

use std::collections::{BTreeMap, BTreeSet};

use anyhow::{Result, anyhow, bail};
use quick_xml::Reader;
use quick_xml::escape::resolve_xml_entity;
use quick_xml::events::{BytesStart, Event};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Person {
    pub name: String,
    pub email: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageUrl {
    #[serde(rename = "type")]
    pub url_type: String,
    pub url: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PluginExport {
    pub tag: String,
    pub plugin: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct DependenciesByTag {
    pub build_depend: Vec<String>,
    pub build_export_depend: Vec<String>,
    pub buildtool_depend: Vec<String>,
    pub buildtool_export_depend: Vec<String>,
    pub exec_depend: Vec<String>,
    pub doc_depend: Vec<String>,
    pub test_depend: Vec<String>,
}

impl DependenciesByTag {
    pub fn all_unique(&self) -> Vec<String> {
        let mut set = BTreeSet::new();
        for list in [
            &self.build_depend,
            &self.build_export_depend,
            &self.buildtool_depend,
            &self.buildtool_export_depend,
            &self.exec_depend,
            &self.doc_depend,
            &self.test_depend,
        ] {
            for dep in list {
                set.insert(dep.clone());
            }
        }
        set.into_iter().collect()
    }

    pub fn roles_for(&self, dep_name: &str) -> Vec<String> {
        let mut roles = Vec::new();
        let pairs: [(&str, &Vec<String>); 7] = [
            ("build_depend", &self.build_depend),
            ("build_export_depend", &self.build_export_depend),
            ("buildtool_depend", &self.buildtool_depend),
            ("buildtool_export_depend", &self.buildtool_export_depend),
            ("exec_depend", &self.exec_depend),
            ("doc_depend", &self.doc_depend),
            ("test_depend", &self.test_depend),
        ];
        for (role, list) in pairs {
            if list.binary_search_by(|s| s.as_str().cmp(dep_name)).is_ok() {
                roles.push(role.to_string());
            }
        }
        roles
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParsedPackageXml {
    pub format: u8,
    pub name: String,
    pub version: String,
    pub description: String,
    pub licenses: Vec<String>,
    pub maintainers: Vec<Person>,
    pub authors: Vec<Person>,
    pub urls: Vec<PackageUrl>,
    pub build_type: String,
    pub is_deprecated: bool,
    pub deprecated: Option<String>,
    pub plugins: Vec<PluginExport>,
    pub dependencies_by_tag: DependenciesByTag,
}

#[derive(Debug, Clone)]
pub struct ConditionContext {
    vars: BTreeMap<String, String>,
}

impl ConditionContext {
    pub fn new(distro: &str, distribution_type: &str, python_version: Option<u32>) -> Self {
        let mut vars = BTreeMap::new();
        vars.insert("ROS_DISTRO".to_string(), distro.to_string());
        vars.insert(
            "ROS_VERSION".to_string(),
            if distribution_type == "ros1" {
                "1".to_string()
            } else {
                "2".to_string()
            },
        );
        vars.insert(
            "ROS_PYTHON_VERSION".to_string(),
            python_version.unwrap_or(3).to_string(),
        );
        Self { vars }
    }

    pub fn with_var(mut self, key: impl Into<String>, value: impl Into<String>) -> Self {
        self.vars.insert(key.into(), value.into());
        self
    }

    pub fn get(&self, key: &str) -> &str {
        self.vars.get(key).map(String::as_str).unwrap_or("")
    }
}

/// Evaluate a REP-149 `condition="..."` expression against `ConditionContext`.
///
/// Grammar per REP-149:
/// - `expr     := or_expr`
/// - `or_expr  := and_expr ( 'or' and_expr )*`
/// - `and_expr := atom ( 'and' atom )*`
/// - `atom     := '(' expr ')' | value op value`
/// - `op       := '==' | '!=' | '<=' | '>=' | '<' | '>'`
/// - `value    := '$' IDENT | '...' | "..." | UNQUOTED_LITERAL`
pub fn evaluate_condition(expr: &str, ctx: &ConditionContext) -> Result<bool> {
    let tokens = tokenize_condition(expr)?;
    if tokens.is_empty() {
        return Ok(true);
    }
    let mut parser = ConditionParser {
        tokens: &tokens,
        pos: 0,
        ctx,
    };
    let result = parser.parse_or()?;
    if parser.pos < parser.tokens.len() {
        bail!(
            "unexpected trailing token {:?} in REP-149 condition: {expr}",
            parser.tokens[parser.pos]
        );
    }
    Ok(result)
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum CondToken {
    LParen,
    RParen,
    And,
    Or,
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
    Var(String),
    Literal(String),
}

fn tokenize_condition(input: &str) -> Result<Vec<CondToken>> {
    let mut tokens = Vec::new();
    let bytes = input.as_bytes();
    let mut i = 0;

    while i < bytes.len() {
        let ch = bytes[i] as char;
        if ch.is_ascii_whitespace() {
            i += 1;
            continue;
        }
        match ch {
            '(' => {
                tokens.push(CondToken::LParen);
                i += 1;
            }
            ')' => {
                tokens.push(CondToken::RParen);
                i += 1;
            }
            '=' => {
                if i + 1 < bytes.len() && bytes[i + 1] == b'=' {
                    tokens.push(CondToken::Eq);
                    i += 2;
                } else {
                    bail!("unexpected '=' in condition: {input}");
                }
            }
            '!' => {
                if i + 1 < bytes.len() && bytes[i + 1] == b'=' {
                    tokens.push(CondToken::Ne);
                    i += 2;
                } else {
                    bail!("unexpected '!' in condition: {input}");
                }
            }
            '<' => {
                if i + 1 < bytes.len() && bytes[i + 1] == b'=' {
                    tokens.push(CondToken::Le);
                    i += 2;
                } else {
                    tokens.push(CondToken::Lt);
                    i += 1;
                }
            }
            '>' => {
                if i + 1 < bytes.len() && bytes[i + 1] == b'=' {
                    tokens.push(CondToken::Ge);
                    i += 2;
                } else {
                    tokens.push(CondToken::Gt);
                    i += 1;
                }
            }
            '\'' | '"' => {
                let quote = bytes[i];
                i += 1;
                let start = i;
                while i < bytes.len() && bytes[i] != quote {
                    i += 1;
                }
                if i >= bytes.len() {
                    bail!("unterminated quoted literal in condition: {input}");
                }
                let lit = &input[start..i];
                tokens.push(CondToken::Literal(lit.to_string()));
                i += 1;
            }
            '$' => {
                i += 1;
                let start = i;
                while i < bytes.len() && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_') {
                    i += 1;
                }
                if i == start {
                    bail!("empty variable name after '$' in condition: {input}");
                }
                tokens.push(CondToken::Var(input[start..i].to_string()));
            }
            _ => {
                let start = i;
                while i < bytes.len() {
                    let c = bytes[i] as char;
                    if c.is_ascii_whitespace()
                        || matches!(c, '(' | ')' | '=' | '!' | '<' | '>' | '\'' | '"' | '$')
                    {
                        break;
                    }
                    i += 1;
                }
                let word = &input[start..i];
                // Determine if keyword `and`/`or` only when not right after an operator
                let prev_is_cmp = matches!(
                    tokens.last(),
                    Some(
                        CondToken::Eq
                            | CondToken::Ne
                            | CondToken::Lt
                            | CondToken::Le
                            | CondToken::Gt
                            | CondToken::Ge
                    )
                );
                if !prev_is_cmp && word == "and" {
                    tokens.push(CondToken::And);
                } else if !prev_is_cmp && word == "or" {
                    tokens.push(CondToken::Or);
                } else {
                    tokens.push(CondToken::Literal(word.to_string()));
                }
            }
        }
    }

    Ok(tokens)
}

struct ConditionParser<'a> {
    tokens: &'a [CondToken],
    pos: usize,
    ctx: &'a ConditionContext,
}

impl<'a> ConditionParser<'a> {
    fn peek(&self) -> Option<&'a CondToken> {
        self.tokens.get(self.pos)
    }

    fn next(&mut self) -> Option<&'a CondToken> {
        let tok = self.tokens.get(self.pos);
        if tok.is_some() {
            self.pos += 1;
        }
        tok
    }

    fn parse_or(&mut self) -> Result<bool> {
        let mut lhs = self.parse_and()?;
        while matches!(self.peek(), Some(CondToken::Or)) {
            self.next();
            let rhs = self.parse_and()?;
            lhs = lhs || rhs;
        }
        Ok(lhs)
    }

    fn parse_and(&mut self) -> Result<bool> {
        let mut lhs = self.parse_atom()?;
        while matches!(self.peek(), Some(CondToken::And)) {
            self.next();
            let rhs = self.parse_atom()?;
            lhs = lhs && rhs;
        }
        Ok(lhs)
    }

    fn parse_atom(&mut self) -> Result<bool> {
        if matches!(self.peek(), Some(CondToken::LParen)) {
            self.next();
            let val = self.parse_or()?;
            match self.next() {
                Some(CondToken::RParen) => Ok(val),
                other => bail!("expected ')' in condition, got {other:?}"),
            }
        } else {
            let lhs = self.parse_value()?;
            let op = self
                .next()
                .ok_or_else(|| anyhow!("expected comparison operator after '{lhs}'"))?;
            let rhs = self.parse_value()?;
            let res = match op {
                CondToken::Eq => lhs == rhs,
                CondToken::Ne => lhs != rhs,
                CondToken::Lt => lhs < rhs,
                CondToken::Le => lhs <= rhs,
                CondToken::Gt => lhs > rhs,
                CondToken::Ge => lhs >= rhs,
                other => bail!("expected comparison operator, got {other:?}"),
            };
            Ok(res)
        }
    }

    fn parse_value(&mut self) -> Result<String> {
        match self.next() {
            Some(CondToken::Var(name)) => Ok(self.ctx.get(name).to_string()),
            Some(CondToken::Literal(lit)) => Ok(lit.clone()),
            other => bail!("expected variable or literal in condition, got {other:?}"),
        }
    }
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

fn check_condition_attr(e: &BytesStart<'_>, ctx: &ConditionContext) -> Result<bool> {
    match get_attr(e, "condition")? {
        Some(cond) => evaluate_condition(&cond, ctx),
        None => Ok(true),
    }
}

/// Parse a REP-127 / REP-140 / REP-149 `package.xml` string with `quick-xml`.
pub fn parse_package_xml(xml: &str, ctx: &ConditionContext) -> Result<ParsedPackageXml> {
    let mut reader = Reader::from_str(xml);
    reader.config_mut().trim_text(false);

    let mut format: u8 = 1;
    let mut name = String::new();
    let mut version = String::new();
    let mut description = String::new();
    let mut licenses: Vec<String> = Vec::new();
    let mut maintainers: Vec<Person> = Vec::new();
    let mut authors: Vec<Person> = Vec::new();
    let mut urls: Vec<PackageUrl> = Vec::new();

    let mut build_depend: BTreeSet<String> = BTreeSet::new();
    let mut build_export_depend: BTreeSet<String> = BTreeSet::new();
    let mut buildtool_depend: BTreeSet<String> = BTreeSet::new();
    let mut buildtool_export_depend: BTreeSet<String> = BTreeSet::new();
    let mut exec_depend: BTreeSet<String> = BTreeSet::new();
    let mut doc_depend: BTreeSet<String> = BTreeSet::new();
    let mut test_depend: BTreeSet<String> = BTreeSet::new();

    let mut build_type: Option<String> = None;
    let mut is_deprecated = false;
    let mut deprecated: Option<String> = None;
    let mut plugins: Vec<PluginExport> = Vec::new();

    let mut stack: Vec<String> = Vec::new();
    let mut text_buf = String::new();
    let mut current_email: Option<String> = None;
    let mut current_url_type: Option<String> = None;
    let mut current_cond_active = true;
    let mut export_child_cond_active = true;

    let mut in_description = false;
    let mut description_depth: usize = 0;

    loop {
        match reader.read_event() {
            Ok(Event::Start(e)) => {
                let tag = e.name().as_ref().to_string();
                let depth = stack.len();

                if depth == 0 && tag == "package" {
                    if let Some(fmt_str) = get_attr(&e, "format")? {
                        format = fmt_str.trim().parse::<u8>().unwrap_or(1);
                    }
                    stack.push(tag);
                    continue;
                }

                if in_description {
                    // Keep tracking nested XHTML inside `<description>`
                    description_depth += 1;
                    stack.push(tag);
                    continue;
                }

                if depth == 1 && stack[0] == "package" {
                    text_buf.clear();
                    current_email = None;
                    current_url_type = None;
                    current_cond_active = check_condition_attr(&e, ctx)?;

                    match tag.as_str() {
                        "description" => {
                            in_description = true;
                            description_depth = 1;
                        }
                        "maintainer" | "author" => {
                            current_email = get_attr(&e, "email")?;
                        }
                        "url" => {
                            current_url_type = get_attr(&e, "type")?;
                        }
                        _ => {}
                    }
                } else if depth == 2 && stack[0] == "package" && stack[1] == "export" {
                    text_buf.clear();
                    export_child_cond_active = check_condition_attr(&e, ctx)?;
                    if export_child_cond_active {
                        if let Some(plugin_val) = get_attr(&e, "plugin")? {
                            plugins.push(PluginExport {
                                tag: tag.clone(),
                                plugin: plugin_val,
                            });
                        }
                        if tag == "deprecated" {
                            is_deprecated = true;
                        }
                    }
                }

                stack.push(tag);
            }
            Ok(Event::Empty(e)) => {
                let tag = e.name().as_ref().to_string();
                let depth = stack.len();

                if depth == 2 && stack[0] == "package" && stack[1] == "export" {
                    let active = check_condition_attr(&e, ctx)?;
                    if active {
                        if let Some(plugin_val) = get_attr(&e, "plugin")? {
                            plugins.push(PluginExport {
                                tag: tag.clone(),
                                plugin: plugin_val,
                            });
                        }
                        if tag == "deprecated" {
                            is_deprecated = true;
                            if deprecated.is_none() {
                                deprecated = Some(String::new());
                            }
                        }
                    }
                }
            }
            Ok(Event::Text(e)) => {
                let content = e.xml10_content();
                if in_description {
                    text_buf.push_str(&content);
                } else if stack.len() == 2 || (stack.len() == 3 && stack[1] == "export") {
                    text_buf.push_str(&content);
                }
            }
            Ok(Event::CData(e)) => {
                let content = e.xml10_content();
                if in_description || stack.len() == 2 || (stack.len() == 3 && stack[1] == "export")
                {
                    text_buf.push_str(&content);
                }
            }
            Ok(Event::GeneralRef(e)) => {
                let resolved = if let Some(ch) = e.resolve_char_ref()? {
                    ch.to_string()
                } else {
                    let ref_name = e.xml10_content();
                    resolve_xml_entity(&ref_name)
                        .map(str::to_string)
                        .unwrap_or_else(|| format!("&{ref_name};"))
                };
                if in_description || stack.len() == 2 || (stack.len() == 3 && stack[1] == "export")
                {
                    text_buf.push_str(&resolved);
                }
            }
            Ok(Event::End(_)) => {
                let Some(tag) = stack.pop() else {
                    continue;
                };
                let depth = stack.len();

                if in_description {
                    description_depth -= 1;
                    if description_depth == 0 {
                        in_description = false;
                        description = text_buf.split_whitespace().collect::<Vec<_>>().join(" ");
                        text_buf.clear();
                    }
                    continue;
                }

                if depth == 1 && stack[0] == "package" {
                    let val = text_buf.trim().to_string();
                    match tag.as_str() {
                        "name" => name = val,
                        "version" => version = val,
                        "license" => {
                            if !val.is_empty() {
                                licenses.push(val);
                            }
                        }
                        "maintainer" => {
                            maintainers.push(Person {
                                name: val,
                                email: current_email.take(),
                            });
                        }
                        "author" => {
                            authors.push(Person {
                                name: val,
                                email: current_email.take(),
                            });
                        }
                        "url" => {
                            let ut = current_url_type
                                .take()
                                .filter(|s| !s.trim().is_empty())
                                .unwrap_or_else(|| "website".to_string());
                            urls.push(PackageUrl {
                                url_type: ut,
                                url: val,
                            });
                        }
                        "depend" if current_cond_active && !val.is_empty() => {
                            build_depend.insert(val.clone());
                            build_export_depend.insert(val.clone());
                            exec_depend.insert(val);
                        }
                        "build_depend" if current_cond_active && !val.is_empty() => {
                            build_depend.insert(val);
                        }
                        "build_export_depend" if current_cond_active && !val.is_empty() => {
                            build_export_depend.insert(val);
                        }
                        "buildtool_depend" if current_cond_active && !val.is_empty() => {
                            buildtool_depend.insert(val);
                        }
                        "buildtool_export_depend" if current_cond_active && !val.is_empty() => {
                            buildtool_export_depend.insert(val);
                        }
                        "exec_depend" if current_cond_active && !val.is_empty() => {
                            exec_depend.insert(val);
                        }
                        "run_depend" if current_cond_active && !val.is_empty() => {
                            // Format 1 <run_depend> maps to both build_export_depend and exec_depend per REP-140
                            build_export_depend.insert(val.clone());
                            exec_depend.insert(val);
                        }
                        "doc_depend" if current_cond_active && !val.is_empty() => {
                            doc_depend.insert(val);
                        }
                        "test_depend" if current_cond_active && !val.is_empty() => {
                            test_depend.insert(val);
                        }
                        _ => {}
                    }
                    text_buf.clear();
                } else if depth == 2 && stack[0] == "package" && stack[1] == "export" {
                    let val = text_buf.trim().to_string();
                    if export_child_cond_active {
                        match tag.as_str() {
                            "build_type" if !val.is_empty() => {
                                if build_type.is_none() {
                                    build_type = Some(val);
                                }
                            }
                            "deprecated" => {
                                is_deprecated = true;
                                if deprecated.is_none() {
                                    deprecated = Some(val);
                                }
                            }
                            _ => {}
                        }
                    }
                    text_buf.clear();
                }
            }
            Ok(Event::Eof) => break,
            Err(err) => {
                bail!(
                    "XML parse error in package.xml at byte {}: {err}",
                    reader.error_position()
                );
            }
            _ => {}
        }
    }

    if name.is_empty() {
        bail!("package.xml is missing required <name> element");
    }

    Ok(ParsedPackageXml {
        format,
        name,
        version,
        description,
        licenses,
        maintainers,
        authors,
        urls,
        build_type: build_type.unwrap_or_else(|| "catkin".to_string()),
        is_deprecated,
        deprecated,
        plugins,
        dependencies_by_tag: DependenciesByTag {
            build_depend: build_depend.into_iter().collect(),
            build_export_depend: build_export_depend.into_iter().collect(),
            buildtool_depend: buildtool_depend.into_iter().collect(),
            buildtool_export_depend: buildtool_export_depend.into_iter().collect(),
            exec_depend: exec_depend.into_iter().collect(),
            doc_depend: doc_depend.into_iter().collect(),
            test_depend: test_depend.into_iter().collect(),
        },
    })
}
