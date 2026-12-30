"""Entities: the lake's three keys (docs/lake-design.md, section 5) and the multi-source image key."""

from feast import Entity
from feast.value_type import ValueType

image = Entity(name="image", join_keys=["isic_id"], value_type=ValueType.STRING, description="ISIC image id")
lesion = Entity(name="lesion", join_keys=["lesion_id"], value_type=ValueType.STRING, description="ISIC lesion id")
patient = Entity(
    name="patient", join_keys=["patient_id"], value_type=ValueType.STRING, description="SYNTHETIC clinic patient id"
)
source_image = Entity(
    name="source_image",
    join_keys=["image_key"],
    value_type=ValueType.STRING,
    description="image of one source: <dataset>:<isic_id> (multi-source)",
)
