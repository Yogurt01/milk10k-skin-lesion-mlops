"""Entities: the lake's three keys (docs/lake-design.md, section 5)."""

from feast import Entity
from feast.value_type import ValueType

image = Entity(name="image", join_keys=["isic_id"], value_type=ValueType.STRING, description="ISIC image id")
lesion = Entity(name="lesion", join_keys=["lesion_id"], value_type=ValueType.STRING, description="ISIC lesion id")
patient = Entity(
    name="patient", join_keys=["patient_id"], value_type=ValueType.STRING, description="SYNTHETIC clinic patient id"
)
