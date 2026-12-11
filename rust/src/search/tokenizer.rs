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

use tantivy::tokenizer::{Token, TokenStream, Tokenizer};
use unicode_normalization::UnicodeNormalization;

pub const ROS_TEXT_TOKENIZER: &str = "ros_text";
pub const ROS_EXACT_TOKENIZER: &str = "ros_exact";

/// Custom ROS identifier & text tokenizer for Tantivy.
///
/// Splits `snake_case`, `kebab-case`, `path/slashes`, `dots`, whitespace, punctuation,
/// and `CamelCase` boundaries (e.g., `nav2_bt_navigator` -> `nav2`, `bt`, `navigator`;
/// `LaserScan` -> `laserscan`, `laser`, `scan`; `PointCloud2` -> `pointcloud2`,
/// `pointcloud`, `point`, `cloud2`, `cloud`) while keeping short versioned identifiers
/// like `tf2`, `ros2`, `nav2` intact without emitting noisy standalone digit tokens.
#[derive(Clone, Default)]
pub struct RosTextTokenizer;

pub struct RosTokenStream {
    tokens: Vec<Token>,
    index: usize,
}

impl TokenStream for RosTokenStream {
    fn advance(&mut self) -> bool {
        if self.index < self.tokens.len() {
            self.index += 1;
            true
        } else {
            false
        }
    }

    fn token(&self) -> &Token {
        &self.tokens[self.index - 1]
    }

    fn token_mut(&mut self) -> &mut Token {
        &mut self.tokens[self.index - 1]
    }
}

impl Tokenizer for RosTextTokenizer {
    type TokenStream<'a> = RosTokenStream;

    fn token_stream<'a>(&'a mut self, text: &'a str) -> Self::TokenStream<'a> {
        let tokens = tokenize_ros_text(text);
        RosTokenStream { tokens, index: 0 }
    }
}

/// Exact-match lowercase + ASCII-folded single-token tokenizer for package/repo/interface names.
#[derive(Clone, Default)]
pub struct RosExactTokenizer;

impl Tokenizer for RosExactTokenizer {
    type TokenStream<'a> = RosTokenStream;

    fn token_stream<'a>(&'a mut self, text: &'a str) -> Self::TokenStream<'a> {
        let folded = ascii_fold_lowercase(text.trim());
        let tokens = if folded.is_empty() {
            Vec::new()
        } else {
            vec![Token {
                offset_from: 0,
                offset_to: text.len(),
                position: 0,
                text: folded,
                position_length: 1,
            }]
        };
        RosTokenStream { tokens, index: 0 }
    }
}

/// Tokenize a string into ROS-normalized lowercase tokens (usable both by Tantivy and query construction).
pub fn ros_text_terms(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    for tok in tokenize_ros_text(text) {
        if !out.contains(&tok.text) {
            out.push(tok.text);
        }
    }
    out
}

fn ascii_fold_lowercase(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.nfkd() {
        if ch.is_ascii() {
            out.push(ch.to_ascii_lowercase());
        } else if ch.is_alphanumeric() {
            for lc in ch.to_lowercase() {
                out.push(lc);
            }
        }
    }
    out
}

fn ascii_fold_preserve_case(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.nfkd() {
        if ch.is_ascii() {
            out.push(ch);
        } else if ch.is_alphanumeric() {
            out.push(ch);
        }
    }
    out
}

fn split_camel_case(segment: &str) -> Vec<String> {
    let chars: Vec<char> = segment.chars().collect();
    if chars.is_empty() {
        return Vec::new();
    }

    let mut parts = Vec::new();
    let mut start = 0;

    for i in 1..chars.len() {
        let prev = chars[i - 1];
        let cur = chars[i];
        let next = chars.get(i + 1).copied();

        let lower_to_upper = prev.is_lowercase() && cur.is_uppercase();
        let acronym_to_word =
            prev.is_uppercase() && cur.is_uppercase() && next.is_some_and(|c| c.is_lowercase());
        let digit_to_upper = prev.is_ascii_digit() && cur.is_uppercase();

        if lower_to_upper || acronym_to_word || digit_to_upper {
            parts.push(chars[start..i].iter().collect::<String>());
            start = i;
        }
    }
    parts.push(chars[start..].iter().collect::<String>());
    parts
}

fn tokenize_ros_text(text: &str) -> Vec<Token> {
    let mut tokens = Vec::new();
    let mut pos: usize = 0;

    // Split on any non-alphanumeric separator (`_`, `-`, `/`, `.`, whitespace, punctuation)
    let mut seg_start: Option<usize> = None;
    for (idx, ch) in text.char_indices() {
        if ch.is_alphanumeric() {
            if seg_start.is_none() {
                seg_start = Some(idx);
            }
        } else if let Some(start) = seg_start.take() {
            emit_segment(&text[start..idx], start, idx, &mut pos, &mut tokens);
        }
    }
    if let Some(start) = seg_start {
        emit_segment(&text[start..], start, text.len(), &mut pos, &mut tokens);
    }

    tokens
}

fn emit_segment(
    raw_seg: &str,
    offset_from: usize,
    offset_to: usize,
    pos: &mut usize,
    tokens: &mut Vec<Token>,
) {
    let folded_case = ascii_fold_preserve_case(raw_seg);
    if folded_case.is_empty() {
        return;
    }

    let full_lower = folded_case.to_lowercase();
    let camel_parts = split_camel_case(&folded_case);

    // Collect deduplicated variants for this segment
    let mut emitted_here: Vec<String> = Vec::new();

    // Always emit the full lowercased segment (e.g. `laserscan`, `pointcloud2`, `nav2`, `lidar`)
    emitted_here.push(full_lower.clone());

    if camel_parts.len() > 1 {
        // Also emit alpha-only prefix if full segment ends with digits (e.g., `pointcloud2` -> `pointcloud`)
        let alpha_prefix = full_lower.trim_end_matches(|c: char| c.is_ascii_digit());
        if alpha_prefix.len() >= 4
            && alpha_prefix != full_lower
            && !emitted_here.contains(&alpha_prefix.to_string())
        {
            emitted_here.push(alpha_prefix.to_string());
        }

        // Emit each CamelCase subtoken
        for part in &camel_parts {
            let p_lower = part.to_lowercase();
            if p_lower.is_empty() {
                continue;
            }
            if !emitted_here.contains(&p_lower) {
                emitted_here.push(p_lower.clone());
            }
            // Strip trailing digits from long subtokens (e.g., `cloud2` -> `cloud`)
            let p_alpha = p_lower.trim_end_matches(|c: char| c.is_ascii_digit());
            if p_alpha.len() >= 4
                && p_alpha != p_lower
                && !emitted_here.contains(&p_alpha.to_string())
            {
                emitted_here.push(p_alpha.to_string());
            }
        }
    }

    for text in emitted_here {
        tokens.push(Token {
            offset_from,
            offset_to,
            position: *pos,
            text,
            position_length: 1,
        });
        *pos += 1;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splits_ros_identifiers_cleanly() {
        assert_eq!(
            ros_text_terms("nav2_bt_navigator"),
            vec!["nav2", "bt", "navigator"]
        );
        assert_eq!(
            ros_text_terms("LaserScan"),
            vec!["laserscan", "laser", "scan"]
        );
        assert_eq!(
            ros_text_terms("NavigateToPose"),
            vec!["navigatetopose", "navigate", "to", "pose"]
        );
        let pc2 = ros_text_terms("PointCloud2");
        assert!(pc2.contains(&"pointcloud2".to_string()));
        assert!(pc2.contains(&"pointcloud".to_string()));
        assert!(pc2.contains(&"point".to_string()));
        assert!(pc2.contains(&"cloud".to_string()));
        // Short identifiers like tf2 / ros2 must not emit bare "2"
        assert_eq!(ros_text_terms("tf2_ros"), vec!["tf2", "ros"]);
        assert_eq!(
            ros_text_terms("msg/LaserScan.msg"),
            vec!["msg", "laserscan", "laser", "scan"]
        );
        // C++ :: namespace splitting (§7.1)
        let ns = ros_text_terms("nav2_core::GlobalPlanner");
        assert!(ns.contains(&"nav2".to_string()));
        assert!(ns.contains(&"core".to_string()));
        assert!(ns.contains(&"globalplanner".to_string()));
        assert!(ns.contains(&"global".to_string()));
        assert!(ns.contains(&"planner".to_string()));
    }
}
