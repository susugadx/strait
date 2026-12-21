use serde::{Deserialize, Deserializer, Serialize, de::Error};

use crate::{Id, Revision, SourceRef, Text, value};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    remote = "Self",
    tag = "kind",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum Draft {
    Article {
        theme: Text,
        rationale: Text,
        demand_hypothesis: Text,
        headline: Text,
        body: Text,
        metric: Text,
        #[serde(deserialize_with = "source_versions")]
        source_versions: Vec<SourceRef>,
    },
    Social {
        body: Text,
        metric: Text,
        #[serde(deserialize_with = "value::object")]
        article: ArticleRef,
        #[serde(deserialize_with = "source_versions")]
        source_versions: Vec<SourceRef>,
    },
    Site {
        body: Text,
        metric: Text,
        #[serde(deserialize_with = "value::object")]
        article: ArticleRef,
        #[serde(deserialize_with = "source_versions")]
        source_versions: Vec<SourceRef>,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ArticleRef {
    pub artifact_id: Id,
    pub revision: Revision,
}

impl Draft {
    pub fn source_versions(&self) -> &[SourceRef] {
        match self {
            Self::Article {
                source_versions, ..
            }
            | Self::Social {
                source_versions, ..
            }
            | Self::Site {
                source_versions, ..
            } => source_versions,
        }
    }

    pub fn kind(&self) -> &'static str {
        match self {
            Self::Article { .. } => "article",
            Self::Social { .. } => "social",
            Self::Site { .. } => "site",
        }
    }

    pub fn article(&self) -> Option<(Id, Revision)> {
        match self {
            Self::Article { .. } => None,
            Self::Social { article, .. } | Self::Site { article, .. } => {
                Some((article.artifact_id, article.revision))
            }
        }
    }
}

fn source_versions<'de, D: Deserializer<'de>>(deserializer: D) -> Result<Vec<SourceRef>, D::Error> {
    let sources = value::unique_objects(deserializer)?;
    if sources.is_empty() {
        return Err(D::Error::custom("source_versions must not be empty"));
    }
    Ok(sources)
}

tagged_object!(Draft);
