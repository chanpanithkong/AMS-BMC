"""Concurrency-safe sequential document numbering (`SELECT ... FOR UPDATE`, SRS BR-DOC-001, AT-DOC-01)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounting import DocumentSequenceModel

DEFAULT_PREFIXES: dict[str, tuple[str, int]] = {
    "journal": ("JV", 6),
    "INV": ("INV", 6),
    "BILL": ("BILL", 6),
    "RV": ("RV", 6),
    "SPV": ("SPV", 6),
    "CN": ("CN", 6),
    "CR": ("CR", 6),
    "PV": ("PV", 6),
    "TR": ("TR", 6),
    "DP": ("DP", 6),
    "WD": ("WD", 6),
    "BC": ("BC", 6),
    "EXP": ("EXP", 6),
    "DR": ("DR", 6),
    "FXR": ("FXR", 6),
}


async def next_document_number(
    db: AsyncSession,
    company_id: str,
    doc_type: str,
    date_str: str,
) -> str:
    year = int(date_str[:4]) if date_str and len(date_str) >= 4 and date_str[:4].isdigit() else 2027
    prefix, padding = DEFAULT_PREFIXES.get(doc_type, (doc_type.upper(), 6))

    stmt = (
        select(DocumentSequenceModel)
        .where(
            DocumentSequenceModel.company_id == company_id,
            DocumentSequenceModel.doc_type == doc_type,
            DocumentSequenceModel.year == year,
        )
        .with_for_update()
    )
    seq = await db.scalar(stmt)
    if seq is None:
        seq = DocumentSequenceModel(
            company_id=company_id,
            doc_type=doc_type,
            year=year,
            prefix=prefix,
            padding=padding,
            next_value=1,
        )
        db.add(seq)
        await db.flush()

    current_val = seq.next_value
    seq.next_value = current_val + 1
    await db.flush()
    return f"{seq.prefix}-{year}-{str(current_val).zfill(seq.padding)}"
