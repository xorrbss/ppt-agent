"""Application service for the feature-gated Master Setup vertical slice."""

from __future__ import annotations


from models.authored_vnext.master.contract import DeckMasterContract
from models.authored_vnext.master.operations import (
    CreateDraftRequest,
    MasterCatalogPage,
    MasterCasRequest,
    MasterRevisionResponse,
    PreviewRequest,
    PreviewResponse,
    RegisterMasterRequest,
    ValidationSummary,
)
from models.authored_vnext.master.slide import (
    SlideDraft,
    SlideSpecV2,
)

from .digests import canonical_digest, seal_master_contract
from .errors import (
    MasterDigestConflictError,
    MasterNotDraftError,
    MasterRevisionConflictError,
    MasterValidationError,
)
from .preview import build_preview
from .repository import AuthoredVNextMasterRepository
from .title_fit import fit_title
from .validation import validate_master


def _seal_slide(
    contract: DeckMasterContract,
    draft: SlideDraft,
    revision: int,
) -> SlideSpecV2:
    if contract.digest is None or contract.font_manifest.digest is None:
        raise ValueError("master contract must be sealed before slide creation")
    title_fit = fit_title(contract, draft.layout_id, draft.title)
    content_digest = canonical_digest(
        {
            "title": draft.title.model_dump(mode="json", by_alias=True),
            "body": draft.body,
        }
    )
    spec_payload = {
        "schemaVersion": "slidespec/v2",
        "slideId": draft.slide_id,
        "revision": revision,
        "layoutId": draft.layout_id,
        "title": draft.title.model_dump(mode="json", by_alias=True),
        "body": draft.body,
        "ownership": {"locked": False, "modelWritable": True},
        "masterDigest": contract.digest,
        "titleFit": title_fit.model_dump(mode="json", by_alias=True),
        "contentDigest": content_digest,
    }
    return SlideSpecV2(
        **spec_payload,
        specDigest=canonical_digest(spec_payload),
    )


class AuthoredVNextMasterService:
    def __init__(self, repository: AuthoredVNextMasterRepository) -> None:
        self.repository = repository

    def get_revision(
        self, master_id: str, revision: int | None = None
    ) -> MasterRevisionResponse:
        return self.repository.get_master(master_id, revision)

    def get_published_revision(self, master_id: str) -> MasterRevisionResponse:
        return self.repository.get_published_master(master_id)

    def list_masters(
        self, *, cursor: str | None, limit: int
    ) -> MasterCatalogPage:
        return self.repository.list_masters(cursor=cursor, limit=limit)

    def register_master(self, request: RegisterMasterRequest) -> MasterRevisionResponse:
        """Allocate the identity server-side and explicitly create draft revision 1."""

        for _ in range(8):
            master_id = self.repository.allocate_master_id()
            contract = request.contract.model_copy(update={"master_id": master_id})
            try:
                return self.create_draft(
                    CreateDraftRequest(
                        contract=contract,
                        visual_direction=request.visual_direction,
                    )
                )
            except MasterRevisionConflictError:
                continue
        raise MasterRevisionConflictError()

    @staticmethod
    def _require_master_cas(
        current: MasterRevisionResponse,
        request: MasterCasRequest,
    ) -> None:
        if current.revision != request.expected_revision:
            raise MasterRevisionConflictError()
        if current.digest != request.expected_digest:
            raise MasterDigestConflictError()

    def create_draft(self, request: CreateDraftRequest) -> MasterRevisionResponse:
        contract = seal_master_contract(request.contract)
        revision = 1 if request.expected_revision is None else request.expected_revision + 1
        record = MasterRevisionResponse(
            master_id=contract.master_id,
            revision=revision,
            digest=contract.digest,
            status="draft",
            contract=contract,
            visual_direction=request.visual_direction,
        )
        self.repository.append_master(
            record,
            expected_revision=request.expected_revision,
            expected_digest=request.expected_digest,
        )
        return record

    def validate_draft(
        self,
        master_id: str,
        request: MasterCasRequest,
    ) -> ValidationSummary:
        current = self.repository.get_master(master_id)
        self._require_master_cas(current, request)
        if current.status != "draft":
            raise MasterNotDraftError()
        return validate_master(current.contract)

    def publish(
        self,
        master_id: str,
        request: MasterCasRequest,
    ) -> MasterRevisionResponse:
        current = self.repository.get_master(master_id)
        self._require_master_cas(current, request)
        if current.status != "draft":
            raise MasterNotDraftError()
        summary = validate_master(current.contract)
        if not summary.valid:
            raise MasterValidationError()
        record = MasterRevisionResponse(
            master_id=current.master_id,
            revision=current.revision + 1,
            digest=current.digest,
            status="published",
            contract=current.contract,
            visual_direction=current.visual_direction,
            validation=summary,
        )
        self.repository.append_master(
            record,
            expected_revision=request.expected_revision,
            expected_digest=request.expected_digest,
        )
        return record

    def preview(self, request: PreviewRequest) -> PreviewResponse:
        master = self.repository.get_master(request.master_id, request.master_revision)
        if master.digest != request.master_digest:
            raise MasterDigestConflictError()
        slide = _seal_slide(master.contract, request.slide, revision=1)
        return build_preview(master.contract, master.revision, slide)
