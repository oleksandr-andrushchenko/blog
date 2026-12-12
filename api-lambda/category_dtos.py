from dataclasses import dataclass

from basic_dtos import UNSET
from catalog_content import UpdateCatalogGuideDTO
from validation import validate_catalog_text, validate_catalog_description


@dataclass(slots=True)
class UpdateCategoryDTO(UpdateCatalogGuideDTO):
    name: str | object = UNSET
    slug: str | object = UNSET
    description: str | object = UNSET
    meta_description: str | object = UNSET
    image_action: str | object = UNSET
    image_filename: str | None | object = UNSET

    def __post_init__(self):
        self.validate_guide()
        if self.name is not UNSET:
            if self.name is None:
                raise ValueError("name must contain between 2 and 80 characters")
            self.name = validate_catalog_text(self.name).strip()
            if not 2 <= len(self.name) <= 80:
                raise ValueError("name must contain between 2 and 80 characters")
        if self.slug is not UNSET:
            raise ValueError("category slug is immutable")
        if self.description is not UNSET:
            self.description = validate_catalog_description(self.description)
        if self.meta_description is not UNSET:
            self.meta_description = validate_catalog_description(self.meta_description)
        if self.image_action is not UNSET and self.image_action not in {"delete", "replace", "keep"}:
            raise ValueError("invalid image action")
