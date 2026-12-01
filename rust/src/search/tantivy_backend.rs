use std::collections::BTreeMap;
use std::path::Path;

use anyhow::{Context, Result};
use tantivy::collector::TopDocs;
use tantivy::directory::MmapDirectory;
use tantivy::query::{BooleanQuery, BoostQuery, DisjunctionMaxQuery, Occur, Query, TermQuery};
use tantivy::schema::{
    FAST, Field, IndexRecordOption, Schema, TextFieldIndexing, TextOptions,
};
use tantivy::{Index, IndexReader, ReloadPolicy, TantivyDocument, Term};

use crate::model::{CatalogSnapshot, DistroCatalog};
use crate::search::tokenizer::{
    ROS_EXACT_TOKENIZER, ROS_TEXT_TOKENIZER, RosExactTokenizer, RosTextTokenizer, ros_text_terms,
};
use crate::search::{
    InterfaceSearchQuery, InterfaceSearchResult, PackageSearchFilter, PackageSearchResult,
    RepoSearchFilter, RepoSearchResult, ScoredInterfaceHit, ScoredPackageHit, ScoredRepoHit,
    SearchBackend, interface_quality_multiplier, package_matches_filter, package_quality_score,
    paginate_hits, parse_reference_time, repo_matches_filter, repo_quality_score, round_score,
};

const WRITER_ARENA_BYTES: usize = 15_000_000;

struct PackageIndexFields {
    exact_name: Field,
    name: Field,
    repo: Field,
    tags: Field,
    interfaces: Field,
    description: Field,
    readme: Field,
    people: Field,
    repo_description: Field,
}

struct InterfaceIndexFields {
    kind: Field,
    exact_name: Field,
    name: Field,
    path: Field,
    package: Field,
    repo: Field,
}

struct RepoIndexFields {
    exact_name: Field,
    name: Field,
    tags: Field,
    description: Field,
    packages: Field,
    readme: Field,
}

struct DistroTantivyIndexes {
    pkg_reader: IndexReader,
    pkg_fields: PackageIndexFields,
    iface_reader: IndexReader,
    iface_fields: InterfaceIndexFields,
    repo_reader: IndexReader,
    repo_fields: RepoIndexFields,
}

/// Tantivy-backed BM25 search engine with custom ROS tokenization and ROS quality re-ranking.
pub struct TantivySearchBackend {
    distros: BTreeMap<String, DistroTantivyIndexes>,
}

impl TantivySearchBackend {
    /// Build in-RAM Tantivy indexes sequentially (keeping peak writer memory at ~15 MB).
    pub fn build_in_ram(snapshot: &CatalogSnapshot) -> Result<Self> {
        let mut distros = BTreeMap::new();
        for (name, catalog) in &snapshot.distros {
            let idxs = build_distro_indexes(catalog, None)
                .with_context(|| format!("failed to build in-RAM Tantivy indexes for '{name}'"))?;
            distros.insert(name.clone(), idxs);
        }
        Ok(Self { distros })
    }

    /// Build mmap-backed Tantivy indexes on disk inside `tantivy_root/<distro>/{packages,interfaces,repos}`
    /// for `--prebuild` artifacts.
    pub fn build_on_disk(snapshot: &CatalogSnapshot, tantivy_root: &Path) -> Result<()> {
        for (name, catalog) in &snapshot.distros {
            let distro_dir = tantivy_root.join(name);
            let _ = build_distro_indexes(catalog, Some(&distro_dir))
                .with_context(|| format!("failed to build on-disk Tantivy indexes for '{name}'"))?;
        }
        Ok(())
    }

    /// Open prebuilt mmap-backed Tantivy indexes from `tantivy_root` (<50ms startup).
    pub fn open_prebuilt(snapshot: &CatalogSnapshot, tantivy_root: &Path) -> Result<Self> {
        let mut distros = BTreeMap::new();
        for name in snapshot.distros.keys() {
            let distro_dir = tantivy_root.join(name);
            let idxs = open_distro_indexes(&distro_dir)
                .with_context(|| format!("failed to open prebuilt Tantivy indexes for '{name}'"))?;
            distros.insert(name.clone(), idxs);
        }
        Ok(Self { distros })
    }
}

fn register_tokenizers(index: &Index) {
    index
        .tokenizers()
        .register(ROS_TEXT_TOKENIZER, RosTextTokenizer);
    index
        .tokenizers()
        .register(ROS_EXACT_TOKENIZER, RosExactTokenizer);
}

fn ros_text_options() -> TextOptions {
    TextOptions::default().set_indexing_options(
        TextFieldIndexing::default()
            .set_tokenizer(ROS_TEXT_TOKENIZER)
            .set_index_option(IndexRecordOption::WithFreqs),
    )
}

fn ros_exact_options() -> TextOptions {
    TextOptions::default().set_indexing_options(
        TextFieldIndexing::default()
            .set_tokenizer(ROS_EXACT_TOKENIZER)
            .set_index_option(IndexRecordOption::Basic),
    )
}

fn build_package_schema() -> (Schema, Field, PackageIndexFields) {
    let mut sb = Schema::builder();
    let idx = sb.add_u64_field("idx", FAST);
    let exact_name = sb.add_text_field("exact_name", ros_exact_options());
    let name = sb.add_text_field("name", ros_text_options());
    let repo = sb.add_text_field("repo", ros_text_options());
    let tags = sb.add_text_field("tags", ros_text_options());
    let interfaces = sb.add_text_field("interfaces", ros_text_options());
    let description = sb.add_text_field("description", ros_text_options());
    let readme = sb.add_text_field("readme", ros_text_options());
    let people = sb.add_text_field("people", ros_text_options());
    let repo_description = sb.add_text_field("repo_description", ros_text_options());
    (
        sb.build(),
        idx,
        PackageIndexFields {
            exact_name,
            name,
            repo,
            tags,
            interfaces,
            description,
            readme,
            people,
            repo_description,
        },
    )
}

fn build_interface_schema() -> (Schema, Field, InterfaceIndexFields) {
    let mut sb = Schema::builder();
    let idx = sb.add_u64_field("idx", FAST);
    let kind = sb.add_text_field("kind", ros_exact_options());
    let exact_name = sb.add_text_field("exact_name", ros_exact_options());
    let name = sb.add_text_field("name", ros_text_options());
    let path = sb.add_text_field("path", ros_text_options());
    let package = sb.add_text_field("package", ros_text_options());
    let repo = sb.add_text_field("repo", ros_text_options());
    (
        sb.build(),
        idx,
        InterfaceIndexFields {
            kind,
            exact_name,
            name,
            path,
            package,
            repo,
        },
    )
}

fn build_repo_schema() -> (Schema, Field, RepoIndexFields) {
    let mut sb = Schema::builder();
    let idx = sb.add_u64_field("idx", FAST);
    let exact_name = sb.add_text_field("exact_name", ros_exact_options());
    let name = sb.add_text_field("name", ros_text_options());
    let tags = sb.add_text_field("tags", ros_text_options());
    let description = sb.add_text_field("description", ros_text_options());
    let packages = sb.add_text_field("packages", ros_text_options());
    let readme = sb.add_text_field("readme", ros_text_options());
    (
        sb.build(),
        idx,
        RepoIndexFields {
            exact_name,
            name,
            tags,
            description,
            packages,
            readme,
        },
    )
}

fn create_index(schema: Schema, dir: Option<&Path>) -> Result<Index> {
    let index = match dir {
        Some(path) => {
            std::fs::create_dir_all(path)
                .with_context(|| format!("failed to create Tantivy dir {}", path.display()))?;
            let mmap_dir = MmapDirectory::open(path)
                .with_context(|| format!("failed to open MmapDirectory {}", path.display()))?;
            Index::create(mmap_dir, schema, Default::default())
                .with_context(|| format!("failed to create Tantivy index at {}", path.display()))?
        }
        None => Index::create_in_ram(schema),
    };
    register_tokenizers(&index);
    Ok(index)
}

fn build_distro_indexes(
    catalog: &DistroCatalog,
    disk_dir: Option<&Path>,
) -> Result<DistroTantivyIndexes> {
    // 1. Packages index
    let (pkg_schema, pkg_idx_field, pkg_fields) = build_package_schema();
    let pkg_dir = disk_dir.map(|d| d.join("packages"));
    let pkg_index = create_index(pkg_schema, pkg_dir.as_deref())?;
    {
        let mut writer = pkg_index.writer_with_num_threads(1, WRITER_ARENA_BYTES)?;
        for (i, pkg) in catalog.packages.iter().enumerate() {
            let mut doc = TantivyDocument::new();
            doc.add_u64(pkg_idx_field, i as u64);
            doc.add_text(pkg_fields.exact_name, &pkg.name);
            doc.add_text(pkg_fields.name, &pkg.name);
            doc.add_text(pkg_fields.repo, &pkg.repo);
            if !pkg.repo_metadata.tags.is_empty() {
                doc.add_text(pkg_fields.tags, pkg.repo_metadata.tags.join(" "));
            }
            let mut iface_buf = String::new();
            for list in [
                &pkg.interfaces.msg_files,
                &pkg.interfaces.srv_files,
                &pkg.interfaces.action_files,
                &pkg.interfaces.launch_files,
            ] {
                for e in list {
                    iface_buf.push_str(&e.name);
                    iface_buf.push(' ');
                    iface_buf.push_str(&e.path);
                    iface_buf.push(' ');
                }
            }
            if !iface_buf.is_empty() {
                doc.add_text(pkg_fields.interfaces, &iface_buf);
            }
            if !pkg.description.is_empty() {
                doc.add_text(pkg_fields.description, &pkg.description);
            }
            if let Some(readme) = &pkg.doc_contents.readme {
                doc.add_text(pkg_fields.readme, readme);
            }
            let mut people_buf = String::new();
            for p in pkg.maintainers.iter().chain(pkg.authors.iter()) {
                people_buf.push_str(&p.name);
                people_buf.push(' ');
                if let Some(email) = &p.email {
                    people_buf.push_str(email);
                    people_buf.push(' ');
                }
            }
            if !people_buf.is_empty() {
                doc.add_text(pkg_fields.people, &people_buf);
            }
            if let Some(rdesc) = &pkg.repo_metadata.description {
                doc.add_text(pkg_fields.repo_description, rdesc);
            }
            writer.add_document(doc)?;
        }
        writer.commit()?;
    }
    let pkg_reader = pkg_index
        .reader_builder()
        .reload_policy(ReloadPolicy::Manual)
        .try_into()?;

    // 2. Interfaces index
    let (iface_schema, iface_idx_field, iface_fields) = build_interface_schema();
    let iface_dir = disk_dir.map(|d| d.join("interfaces"));
    let iface_index = create_index(iface_schema, iface_dir.as_deref())?;
    {
        let mut writer = iface_index.writer_with_num_threads(1, WRITER_ARENA_BYTES)?;
        for (i, iface) in catalog.interfaces.iter().enumerate() {
            let mut doc = TantivyDocument::new();
            doc.add_u64(iface_idx_field, i as u64);
            doc.add_text(iface_fields.kind, &iface.kind);
            doc.add_text(iface_fields.exact_name, &iface.name);
            doc.add_text(iface_fields.name, &iface.name);
            doc.add_text(iface_fields.path, &iface.path);
            doc.add_text(iface_fields.package, &iface.package);
            doc.add_text(iface_fields.repo, &iface.repo);
            writer.add_document(doc)?;
        }
        writer.commit()?;
    }
    let iface_reader = iface_index
        .reader_builder()
        .reload_policy(ReloadPolicy::Manual)
        .try_into()?;

    // 3. Repos index
    let (repo_schema, repo_idx_field, repo_fields) = build_repo_schema();
    let repo_dir = disk_dir.map(|d| d.join("repos"));
    let repo_index = create_index(repo_schema, repo_dir.as_deref())?;
    {
        let mut writer = repo_index.writer_with_num_threads(1, WRITER_ARENA_BYTES)?;
        for (i, repo) in catalog.repos.iter().enumerate() {
            let mut doc = TantivyDocument::new();
            doc.add_u64(repo_idx_field, i as u64);
            doc.add_text(repo_fields.exact_name, &repo.name);
            doc.add_text(repo_fields.name, &repo.name);
            if !repo.tags.is_empty() {
                doc.add_text(repo_fields.tags, repo.tags.join(" "));
            }
            if let Some(desc) = &repo.description {
                doc.add_text(repo_fields.description, desc);
            }
            if !repo.packages.is_empty() {
                doc.add_text(repo_fields.packages, repo.packages.join(" "));
            }
            if let Some(readme) = &repo.readme_text {
                doc.add_text(repo_fields.readme, readme);
            }
            writer.add_document(doc)?;
        }
        writer.commit()?;
    }
    let repo_reader = repo_index
        .reader_builder()
        .reload_policy(ReloadPolicy::Manual)
        .try_into()?;

    Ok(DistroTantivyIndexes {
        pkg_reader,
        pkg_fields,
        iface_reader,
        iface_fields,
        repo_reader,
        repo_fields,
    })
}

fn open_distro_indexes(distro_dir: &Path) -> Result<DistroTantivyIndexes> {
    let pkg_index = Index::open_in_dir(distro_dir.join("packages"))?;
    register_tokenizers(&pkg_index);
    let ps = pkg_index.schema();
    let pkg_fields = PackageIndexFields {
        exact_name: ps.get_field("exact_name")?,
        name: ps.get_field("name")?,
        repo: ps.get_field("repo")?,
        tags: ps.get_field("tags")?,
        interfaces: ps.get_field("interfaces")?,
        description: ps.get_field("description")?,
        readme: ps.get_field("readme")?,
        people: ps.get_field("people")?,
        repo_description: ps.get_field("repo_description")?,
    };
    let pkg_reader = pkg_index
        .reader_builder()
        .reload_policy(ReloadPolicy::Manual)
        .try_into()?;

    let iface_index = Index::open_in_dir(distro_dir.join("interfaces"))?;
    register_tokenizers(&iface_index);
    let is = iface_index.schema();
    let iface_fields = InterfaceIndexFields {
        kind: is.get_field("kind")?,
        exact_name: is.get_field("exact_name")?,
        name: is.get_field("name")?,
        path: is.get_field("path")?,
        package: is.get_field("package")?,
        repo: is.get_field("repo")?,
    };
    let iface_reader = iface_index
        .reader_builder()
        .reload_policy(ReloadPolicy::Manual)
        .try_into()?;

    let repo_index = Index::open_in_dir(distro_dir.join("repos"))?;
    register_tokenizers(&repo_index);
    let rs = repo_index.schema();
    let repo_fields = RepoIndexFields {
        exact_name: rs.get_field("exact_name")?,
        name: rs.get_field("name")?,
        tags: rs.get_field("tags")?,
        description: rs.get_field("description")?,
        packages: rs.get_field("packages")?,
        readme: rs.get_field("readme")?,
    };
    let repo_reader = repo_index
        .reader_builder()
        .reload_policy(ReloadPolicy::Manual)
        .try_into()?;

    Ok(DistroTantivyIndexes {
        pkg_reader,
        pkg_fields,
        iface_reader,
        iface_fields,
        repo_reader,
        repo_fields,
    })
}

fn build_boosted_query(
    raw_query: &str,
    exact_field: Field,
    weighted_fields: &[(Field, f32)],
) -> Option<Box<dyn Query>> {
    let trimmed = raw_query.trim();
    if trimmed.is_empty() {
        return None;
    }

    let terms = ros_text_terms(trimmed);
    let mut top_clauses: Vec<(Occur, Box<dyn Query>)> = Vec::new();

    // Exact identifier boost on whole query (and individual whitespace tokens)
    let exact_whole = trimmed.to_ascii_lowercase();
    top_clauses.push((
        Occur::Should,
        Box::new(BoostQuery::new(
            Box::new(TermQuery::new(
                Term::from_field_text(exact_field, &exact_whole),
                IndexRecordOption::Basic,
            )),
            12.0,
        )),
    ));
    for word in trimmed.split_whitespace() {
        let lw = word.to_ascii_lowercase();
        if lw != exact_whole {
            top_clauses.push((
                Occur::Should,
                Box::new(BoostQuery::new(
                    Box::new(TermQuery::new(
                        Term::from_field_text(exact_field, &lw),
                        IndexRecordOption::Basic,
                    )),
                    6.0,
                )),
            ));
        }
    }

    // Per-term DisjunctionMax across boosted text fields (with tie_breaker = 0.25 so
    // matching in multiple fields still adds a gentle bonus without drowning out BM25).
    for term_str in &terms {
        let field_queries: Vec<Box<dyn Query>> = weighted_fields
            .iter()
            .map(|&(field, boost)| {
                let tq: Box<dyn Query> = Box::new(TermQuery::new(
                    Term::from_field_text(field, term_str),
                    IndexRecordOption::WithFreqs,
                ));
                Box::new(BoostQuery::new(tq, boost)) as Box<dyn Query>
            })
            .collect();
        let dmax = DisjunctionMaxQuery::with_tie_breaker(field_queries, 0.25);
        top_clauses.push((Occur::Should, Box::new(dmax)));
    }

    Some(Box::new(BooleanQuery::new(top_clauses)))
}

fn search_index_scored(
    reader: &IndexReader,
    query: &dyn Query,
    max_candidates: usize,
) -> Vec<(usize, f64)> {
    let searcher = reader.searcher();
    if max_candidates == 0 || searcher.num_docs() == 0 {
        return Vec::new();
    }
    let collector = TopDocs::with_limit(max_candidates).order_by_score();
    let Ok(top_docs) = searcher.search(query, &collector) else {
        return Vec::new();
    };

    let mut out = Vec::with_capacity(top_docs.len());
    for (score, addr) in top_docs {
        let seg_reader = searcher.segment_reader(addr.segment_ord);
        if let Ok(col) = seg_reader.fast_fields().u64("idx")
            && let Some(idx) = col.first(addr.doc_id)
        {
            out.push((idx as usize, f64::from(score)));
        }
    }
    out
}

impl SearchBackend for TantivySearchBackend {
    fn search_packages(
        &self,
        distro: &DistroCatalog,
        filter: &PackageSearchFilter,
    ) -> PackageSearchResult {
        let ref_time = parse_reference_time(&distro.last_updated);
        let trimmed = filter.query.trim();

        if trimmed.is_empty() {
            let mut hits: Vec<ScoredPackageHit> = distro
                .packages
                .iter()
                .enumerate()
                .filter(|(_, pkg)| package_matches_filter(pkg, filter))
                .map(|(idx, pkg)| ScoredPackageHit {
                    package_idx: idx,
                    score: round_score(package_quality_score(pkg, ref_time)),
                })
                .collect();

            hits.sort_by(|a, b| {
                b.score
                    .total_cmp(&a.score)
                    .then_with(|| distro.packages[a.package_idx].name.cmp(&distro.packages[b.package_idx].name))
            });
            let (total_matches, hits) = paginate_hits(hits, filter.offset, filter.limit);
            return PackageSearchResult { total_matches, hits };
        }

        let Some(d_idx) = self.distros.get(&distro.name) else {
            return PackageSearchResult {
                total_matches: 0,
                hits: Vec::new(),
            };
        };

        let weighted = [
            (d_idx.pkg_fields.name, 6.0),
            (d_idx.pkg_fields.tags, 3.8),
            (d_idx.pkg_fields.interfaces, 3.5),
            (d_idx.pkg_fields.repo, 3.0),
            (d_idx.pkg_fields.description, 2.5),
            (d_idx.pkg_fields.people, 1.5),
            (d_idx.pkg_fields.repo_description, 1.5),
            (d_idx.pkg_fields.readme, 1.0),
        ];

        let Some(query) = build_boosted_query(trimmed, d_idx.pkg_fields.exact_name, &weighted)
        else {
            return PackageSearchResult {
                total_matches: 0,
                hits: Vec::new(),
            };
        };

        let raw_hits = search_index_scored(
            &d_idx.pkg_reader,
            query.as_ref(),
            distro.packages.len().max(1),
        );

        let mut hits: Vec<ScoredPackageHit> = raw_hits
            .into_iter()
            .filter_map(|(pkg_idx, bm25)| {
                let pkg = distro.packages.get(pkg_idx)?;
                if !package_matches_filter(pkg, filter) {
                    return None;
                }
                let q_mult = package_quality_score(pkg, ref_time);
                Some(ScoredPackageHit {
                    package_idx: pkg_idx,
                    score: round_score(bm25 * q_mult),
                })
            })
            .collect();

        hits.sort_by(|a, b| {
            b.score
                .total_cmp(&a.score)
                .then_with(|| distro.packages[a.package_idx].name.cmp(&distro.packages[b.package_idx].name))
        });

        let (total_matches, hits) = paginate_hits(hits, filter.offset, filter.limit);
        PackageSearchResult { total_matches, hits }
    }

    fn search_interfaces(
        &self,
        distro: &DistroCatalog,
        query: &InterfaceSearchQuery,
    ) -> InterfaceSearchResult {
        let trimmed = query.query.trim();
        let kind_filter = query.kind.as_deref().map(str::to_ascii_lowercase);

        if trimmed.is_empty() {
            let mut hits: Vec<ScoredInterfaceHit> = distro
                .interfaces
                .iter()
                .enumerate()
                .filter(|(_, iface)| {
                    kind_filter
                        .as_deref()
                        .is_none_or(|k| iface.kind == k)
                })
                .map(|(idx, iface)| ScoredInterfaceHit {
                    interface_idx: idx,
                    score: round_score(interface_quality_multiplier(iface)),
                })
                .collect();
            hits.sort_by(|a, b| {
                let ia = &distro.interfaces[a.interface_idx];
                let ib = &distro.interfaces[b.interface_idx];
                b.score
                    .total_cmp(&a.score)
                    .then_with(|| ia.package.cmp(&ib.package))
                    .then_with(|| ia.kind.cmp(&ib.kind))
                    .then_with(|| ia.path.cmp(&ib.path))
            });
            let (total_matches, hits) = paginate_hits(hits, query.offset, query.limit);
            return InterfaceSearchResult { total_matches, hits };
        }

        let Some(d_idx) = self.distros.get(&distro.name) else {
            return InterfaceSearchResult {
                total_matches: 0,
                hits: Vec::new(),
            };
        };

        let weighted = [
            (d_idx.iface_fields.name, 6.0),
            (d_idx.iface_fields.path, 3.0),
            (d_idx.iface_fields.package, 2.5),
            (d_idx.iface_fields.repo, 1.0),
        ];

        let Some(text_q) = build_boosted_query(trimmed, d_idx.iface_fields.exact_name, &weighted)
        else {
            return InterfaceSearchResult {
                total_matches: 0,
                hits: Vec::new(),
            };
        };

        let full_q: Box<dyn Query> = if let Some(ref k) = kind_filter {
            Box::new(BooleanQuery::new(vec![
                (Occur::Must, text_q),
                (
                    Occur::Must,
                    Box::new(TermQuery::new(
                        Term::from_field_text(d_idx.iface_fields.kind, k),
                        IndexRecordOption::Basic,
                    )),
                ),
            ]))
        } else {
            text_q
        };

        let raw_hits = search_index_scored(
            &d_idx.iface_reader,
            full_q.as_ref(),
            distro.interfaces.len().max(1),
        );

        let mut hits: Vec<ScoredInterfaceHit> = raw_hits
            .into_iter()
            .filter_map(|(iface_idx, bm25)| {
                let iface = distro.interfaces.get(iface_idx)?;
                if let Some(ref k) = kind_filter
                    && iface.kind != *k
                {
                    return None;
                }
                Some(ScoredInterfaceHit {
                    interface_idx: iface_idx,
                    score: round_score(bm25 * interface_quality_multiplier(iface)),
                })
            })
            .collect();

        hits.sort_by(|a, b| {
            let ia = &distro.interfaces[a.interface_idx];
            let ib = &distro.interfaces[b.interface_idx];
            b.score
                .total_cmp(&a.score)
                .then_with(|| ia.package.cmp(&ib.package))
                .then_with(|| ia.kind.cmp(&ib.kind))
                .then_with(|| ia.path.cmp(&ib.path))
        });

        let (total_matches, hits) = paginate_hits(hits, query.offset, query.limit);
        InterfaceSearchResult { total_matches, hits }
    }

    fn search_repos(
        &self,
        distro: &DistroCatalog,
        filter: &RepoSearchFilter,
    ) -> RepoSearchResult {
        let ref_time = parse_reference_time(&distro.last_updated);
        let trimmed = filter.query.trim();

        if trimmed.is_empty() {
            let mut hits: Vec<ScoredRepoHit> = distro
                .repos
                .iter()
                .enumerate()
                .filter(|(_, repo)| repo_matches_filter(repo, filter))
                .map(|(idx, repo)| ScoredRepoHit {
                    repo_idx: idx,
                    score: round_score(repo_quality_score(repo, ref_time)),
                })
                .collect();
            hits.sort_by(|a, b| {
                b.score
                    .total_cmp(&a.score)
                    .then_with(|| distro.repos[a.repo_idx].name.cmp(&distro.repos[b.repo_idx].name))
            });
            let (total_matches, hits) = paginate_hits(hits, filter.offset, filter.limit);
            return RepoSearchResult { total_matches, hits };
        }

        let Some(d_idx) = self.distros.get(&distro.name) else {
            return RepoSearchResult {
                total_matches: 0,
                hits: Vec::new(),
            };
        };

        let weighted = [
            (d_idx.repo_fields.name, 6.0),
            (d_idx.repo_fields.tags, 3.8),
            (d_idx.repo_fields.description, 2.5),
            (d_idx.repo_fields.packages, 2.5),
            (d_idx.repo_fields.readme, 1.0),
        ];

        let Some(query) = build_boosted_query(trimmed, d_idx.repo_fields.exact_name, &weighted)
        else {
            return RepoSearchResult {
                total_matches: 0,
                hits: Vec::new(),
            };
        };

        let raw_hits = search_index_scored(
            &d_idx.repo_reader,
            query.as_ref(),
            distro.repos.len().max(1),
        );

        let mut hits: Vec<ScoredRepoHit> = raw_hits
            .into_iter()
            .filter_map(|(repo_idx, bm25)| {
                let repo = distro.repos.get(repo_idx)?;
                if !repo_matches_filter(repo, filter) {
                    return None;
                }
                let q_mult = repo_quality_score(repo, ref_time);
                Some(ScoredRepoHit {
                    repo_idx,
                    score: round_score(bm25 * q_mult),
                })
            })
            .collect();

        hits.sort_by(|a, b| {
            b.score
                .total_cmp(&a.score)
                .then_with(|| distro.repos[a.repo_idx].name.cmp(&distro.repos[b.repo_idx].name))
        });

        let (total_matches, hits) = paginate_hits(hits, filter.offset, filter.limit);
        RepoSearchResult { total_matches, hits }
    }
}
