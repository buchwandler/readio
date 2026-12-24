"""SSMDConvert public source inspection adapters for workflow orchestration."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import ssmdconvert  # type: ignore[import-not-found]


def inspect_source(source: str | Path) -> Any:
    """Inspect a source or existing bundle through SSMDConvert's public API."""
    return ssmdconvert.inspect_bundle_source(source)


def inspect_source_provenance(
    source: str | Path,
    bundle: str | Path,
    *,
    expected_conversion_options: Any | None = None,
    expected_pronunciations: Mapping[str, str] | None = None,
) -> Any:
    """Compare source and effective conversion settings through SSMDConvert."""
    inspector = getattr(ssmdconvert, "inspect_bundle_source_provenance", None)
    if not callable(inspector):
        raise TypeError(
            "This SSMDConvert version does not expose read-only source provenance inspection."
        )
    if expected_conversion_options is None:
        return inspector(source, bundle)
    if getattr(ssmdconvert, "BUNDLE_CONVERSION_IDENTITY_SCHEMA", None) != (
        "ssmdconvert.bundle-conversion-identity.v1"
    ):
        raise TypeError(
            "This SSMDConvert version does not expose settings-aware bundle identity inspection."
        )
    return inspector(
        source,
        bundle,
        expected_conversion_options=expected_conversion_options,
        expected_pronunciations=expected_pronunciations,
    )
