from src.learn.dedupe import CanonicalHypothesis, dedupe_summary, deduplicate
from src.learn.detector_gen import (
    Detector,
    DetectorGenerationError,
    generate_all,
    generate_detector,
)
from src.learn.extract import HypothesisSpec, extract_all, extract_from_document
from src.learn.ingest import ForbiddenSourceError, SourceDocument, SourceIngester, SourceType
from src.learn.statistics import (
    DeflatedSharpeResult,
    HypothesisVerdict,
    deflated_sharpe_ratio,
    judge_hypothesis,
    trial_variance_from_sharpes,
)
from src.learn.validate import ValidationReport, load_rejections, validate_all

__all__ = [
    "CanonicalHypothesis", "DeflatedSharpeResult", "Detector", "DetectorGenerationError",
    "ForbiddenSourceError", "HypothesisSpec", "HypothesisVerdict", "SourceDocument",
    "SourceIngester", "SourceType", "ValidationReport", "deduplicate", "dedupe_summary",
    "deflated_sharpe_ratio", "extract_all", "extract_from_document", "generate_all",
    "generate_detector", "judge_hypothesis", "load_rejections", "trial_variance_from_sharpes",
    "validate_all",
]
