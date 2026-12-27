from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Text
from sqlalchemy.orm import relationship
from app.db.database import Base


class EvaluationRecord(Base):
    __tablename__ = "evaluations"

    id = Column(Integer, primary_key=True, index=True)
    filename = Column(String, nullable=False)
    organization_name = Column(String, nullable=True)
    document_type = Column(String, nullable=False)
    important_dates = Column(JSON, default=list)
    confidence_score = Column(Integer, nullable=False)
    compliance_score = Column(Integer, nullable=False)
    status = Column(String, nullable=False)
    flags = Column(JSON, default=list)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


# ---------------------------------------------------------
# PHASE 1: Vendor-Centric Multi-Document Schema
# ---------------------------------------------------------

class Vendor(Base):
    __tablename__ = "vendors"

    id = Column(Integer, primary_key=True, index=True)
    legal_name = Column(String, nullable=False, index=True)
    entity_type = Column(String, nullable=False)  # COMPANY, INDIVIDUAL, FIRM_LLP
    status = Column(String, default="DRAFT", nullable=False)  # DRAFT, IN_REVIEW, APPROVED, REJECTED, SUSPENDED
    created_by = Column(String, default="system")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    documents = relationship("VendorDocument", back_populates="vendor", cascade="all, delete-orphan")
    evaluations = relationship("VendorEvaluation", back_populates="vendor", cascade="all, delete-orphan")


class VendorDocument(Base):
    __tablename__ = "vendor_documents"

    id = Column(Integer, primary_key=True, index=True)
    vendor_id = Column(Integer, ForeignKey("vendors.id"), nullable=False, index=True)
    filename = Column(String, nullable=False)
    doc_type = Column(String, nullable=False)  # Normalized: PAN, GST, INCORPORATION, INVOICE, TRADE_LICENSE, etc.
    file_ref = Column(String, nullable=True)
    extracted_json = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    vendor = relationship("Vendor", back_populates="documents")
    flags = relationship("Flag", back_populates="document")


class VendorEvaluation(Base):
    __tablename__ = "vendor_evaluations"

    id = Column(Integer, primary_key=True, index=True)
    vendor_id = Column(Integer, ForeignKey("vendors.id"), nullable=False, index=True)
    score = Column(Integer, nullable=False)
    verdict = Column(String, nullable=False)  # APPROVED, REVIEW_REQUIRED, REJECTED
    knockout_triggered = Column(JSON, default=list)
    policy_version = Column(String, nullable=False)
    policy_hash = Column(String(64), nullable=True)
    policy_snapshot = Column(JSON, nullable=True)
    evaluated_as_of = Column(String(10), nullable=True)
    canonical_tax_ids = Column(JSON, nullable=True)
    evaluated_by = Column(String, default="system")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    vendor = relationship("Vendor", back_populates="evaluations")
    flags = relationship("Flag", back_populates="evaluation", cascade="all, delete-orphan")



class Flag(Base):
    __tablename__ = "flags"

    id = Column(Integer, primary_key=True, index=True)
    evaluation_id = Column(Integer, ForeignKey("vendor_evaluations.id"), nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("vendor_documents.id"), nullable=True)
    rule_id = Column(String, nullable=False, index=True)
    severity = Column(String, nullable=False)  # LOW, MEDIUM, HIGH
    message = Column(Text, nullable=False)
    evidence = Column(JSON, nullable=True)

    evaluation = relationship("VendorEvaluation", back_populates="flags")
    document = relationship("VendorDocument", back_populates="flags")
