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

use url::Url;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SynthesizedUrls {
    pub repo_browse_uri: String,
    pub repo_raw_uri: Option<String>,
    pub pkg_browse_uri: String,
    pub pkg_raw_uri: Option<String>,
    pub docs_uri: String,
    pub supports_subpaths: bool,
}

/// Normalize git/SSH/HTTP repository URIs per contract §3.8:
/// - `git@host:owner/repo(.git)` -> `https://host/owner/repo`
/// - `git://host/path(.git)` -> `https://host/path`
/// - strip trailing `/` and trailing `.git`.
pub fn normalize_repo_uri(uri: &str) -> String {
    let trimmed = uri.trim();
    let converted = if let Some(rest) = trimmed.strip_prefix("git@") {
        if let Some((host, path)) = rest.split_once(':') {
            format!("https://{host}/{}", path.trim_start_matches('/'))
        } else {
            trimmed.to_string()
        }
    } else if let Some(rest) = trimmed.strip_prefix("git://") {
        format!("https://{rest}")
    } else {
        trimmed.to_string()
    };

    let mut clean = converted.trim_end_matches('/').to_string();
    if let Some(stripped) = clean.strip_suffix(".git") {
        clean = stripped.to_string();
    }
    clean
}

/// Synthesize deterministic repo/package `browse_uri`, `raw_uri`, and `docs_uri` per contract §3.8.
pub fn synthesize_urls(
    uri: &str,
    browse_ref: &str,
    raw_ref: &str,
    pkg_path: &str,
    distro: &str,
    pkg_name: &str,
    dist_type: &str,
) -> SynthesizedUrls {
    let clean = normalize_repo_uri(uri);
    let parsed = Url::parse(&clean).ok();
    let host = parsed
        .as_ref()
        .and_then(|u| u.host_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let path = parsed
        .as_ref()
        .map(|u| u.path().trim_start_matches('/').to_string())
        .unwrap_or_default();

    let sub = if pkg_path.is_empty() || pkg_path == "." {
        ""
    } else {
        pkg_path.trim_matches('/')
    };

    let (repo_browse_uri, repo_raw_uri, supports_subpaths) = if host == "github.com" {
        (
            format!("https://github.com/{path}/tree/{browse_ref}"),
            Some(format!(
                "https://raw.githubusercontent.com/{path}/{raw_ref}"
            )),
            true,
        )
    } else if host == "gitlab.com" || host.contains("gitlab") {
        (
            format!("https://{host}/{path}/-/tree/{browse_ref}"),
            Some(format!("https://{host}/{path}/-/raw/{raw_ref}")),
            true,
        )
    } else if host == "bitbucket.org" {
        (
            format!("https://bitbucket.org/{path}/src/{browse_ref}"),
            Some(format!("https://bitbucket.org/{path}/raw/{raw_ref}")),
            true,
        )
    } else {
        (clean, None, false)
    };

    let (pkg_browse_uri, pkg_raw_uri) = if supports_subpaths {
        let pb = if sub.is_empty() {
            repo_browse_uri.clone()
        } else {
            format!("{repo_browse_uri}/{sub}")
        };
        let pr = match (&repo_raw_uri, sub.is_empty()) {
            (Some(r), false) => Some(format!("{r}/{sub}")),
            (Some(r), true) => Some(r.clone()),
            (None, _) => None,
        };
        (pb, pr)
    } else {
        (repo_browse_uri.clone(), repo_raw_uri.clone())
    };

    let docs_uri = if dist_type == "ros1" {
        format!("https://docs.ros.org/en/{distro}/api/{pkg_name}/html/")
    } else {
        format!("https://docs.ros.org/en/{distro}/p/{pkg_name}/")
    };

    SynthesizedUrls {
        repo_browse_uri,
        repo_raw_uri,
        pkg_browse_uri,
        pkg_raw_uri,
        docs_uri,
        supports_subpaths,
    }
}

/// Join a relative file path onto package browse/raw URLs respecting host subpath support.
pub fn file_urls(
    base_browse: &str,
    base_raw: Option<&str>,
    supports_subpaths: bool,
    rel_path: &str,
) -> (String, Option<String>) {
    let rel = rel_path.trim_start_matches('/');
    let browse = if supports_subpaths && !rel.is_empty() {
        format!("{base_browse}/{rel}")
    } else {
        base_browse.to_string()
    };
    let raw = base_raw.map(|r| {
        if rel.is_empty() {
            r.to_string()
        } else {
            format!("{r}/{rel}")
        }
    });
    (browse, raw)
}

/// Extract interface short name per contract §3.9.
pub fn short_interface_name(kind: &str, rel_path: &str) -> String {
    let fname = rel_path.rsplit('/').next().unwrap_or(rel_path);
    match kind {
        "msg" => fname.strip_suffix(".msg").unwrap_or(fname).to_string(),
        "srv" => fname.strip_suffix(".srv").unwrap_or(fname).to_string(),
        "action" => fname.strip_suffix(".action").unwrap_or(fname).to_string(),
        "launch" => {
            for suffix in [
                ".launch.py",
                ".launch.xml",
                ".launch.yaml",
                ".launch.yml",
                ".launch",
                ".py",
                ".xml",
                ".yaml",
                ".yml",
            ] {
                if let Some(stem) = fname.strip_suffix(suffix) {
                    return stem.to_string();
                }
            }
            fname.to_string()
        }
        _ => fname.to_string(),
    }
}

/// Infer RST vs Markdown filename for repo-root docs (`README` / `CONTRIBUTING`) per §3.8.
pub fn looks_like_rst(content: &str) -> bool {
    content.contains(".. ") || content.contains("`_") || content.contains("::\n")
}

/// Expand `{package}`, `{version}`, and `{upstream_version}` placeholders in a release tag template.
pub fn expand_release_tag(template: &str, package: &str, release_version: &str) -> String {
    let upstream = release_version.split('-').next().unwrap_or(release_version);
    template
        .replace("{package}", package)
        .replace("{version}", release_version)
        .replace("{upstream_version}", upstream)
}

/// Derive a Format 3 JSON+gzip extended cache URL from a standard `distribution_cache` URL per contract §1.2:
/// - `*-cache.yaml.gz` -> `*-extended-cache.json.gz`
/// - `*-cache.yaml`    -> `*-extended-cache.json`
/// - `*.yaml.gz`       -> `*-extended.json.gz`
/// - `*.yaml`          -> `*-extended.json`
/// - otherwise `<base>-extended` (preserving `?query`).
pub fn derive_extended_cache_url(distribution_cache_url: &str) -> String {
    let (base, query) = match distribution_cache_url.split_once('?') {
        Some((b, q)) => (b, Some(q)),
        None => (distribution_cache_url, None),
    };

    let derived = if let Some(prefix) = base.strip_suffix("-cache.yaml.gz") {
        format!("{prefix}-extended-cache.json.gz")
    } else if let Some(prefix) = base.strip_suffix("-cache.yaml") {
        format!("{prefix}-extended-cache.json")
    } else if let Some(prefix) = base.strip_suffix(".yaml.gz") {
        format!("{prefix}-extended.json.gz")
    } else if let Some(prefix) = base.strip_suffix(".yaml") {
        format!("{prefix}-extended.json")
    } else {
        format!("{base}-extended")
    };

    match query {
        Some(q) => format!("{derived}?{q}"),
        None => derived,
    }
}
