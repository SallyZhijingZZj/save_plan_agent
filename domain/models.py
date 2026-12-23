"""Coordinates and measurements are metres; east +X, north +Y."""

import math

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Exclusion(StrictModel):
    """Rectangular cutout, in metres relative to the parent's southwest corner."""

    x: float = Field(ge=0)
    y: float = Field(ge=0)
    width: float = Field(gt=0)
    depth: float = Field(gt=0)


class Room(StrictModel):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]*$")
    label: str
    x: float
    y: float
    width: float = Field(gt=0)
    depth: float = Field(gt=0)
    exclusions: list[Exclusion] = Field(
        default_factory=list,
        description="Cutouts in metres, with local southwest x/y offsets; subtract their union from the bounding rectangle",
    )
    show_label: bool = True

    @model_validator(mode="after")
    def valid_footprint(self):
        from floorplan_agent.domain.geometry import footprint_cells

        for index, cut in enumerate(self.exclusions):
            # Only absorb numerical noise, not genuinely out-of-bounds geometry.
            epsilon = 1e-9
            right, top = cut.x + cut.width, cut.y + cut.depth
            if (
                cut.x >= self.width
                or cut.y >= self.depth
                or right > self.width + epsilon
                or top > self.depth + epsilon
            ):
                raise ValueError(
                    f"Room/overlay {self.id}, exclusion {index}: local bounds "
                    f"({cut.x}, {cut.y}) to ({right}, {top}) must fit inside "
                    f"width={self.width}, depth={self.depth}. "
                    "Use local southwest offsets, not world coordinates; "
                    "require x+width <= parent width and y+depth <= parent depth."
                )
            if right > self.width:
                cut.width = self.width - cut.x
            if top > self.depth:
                cut.depth = self.depth - cut.y
        if not footprint_cells(self):
            raise ValueError("Exclusions remove the entire footprint")
        return self


class Overlay(Room):
    """A planar marker with optional cutouts above room surfaces."""

    z: float = Field(default=0.01, gt=0)
    label_z: float = Field(default=0.02, gt=0)

    @model_validator(mode="after")
    def label_above_surface(self):
        if self.label_z <= self.z:
            raise ValueError("Overlay label_z must be above z")
        return self


class Wall(StrictModel):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]*$")
    start: tuple[float, float]
    end: tuple[float, float]
    thickness: float = Field(gt=0)
    # Openings are distances along the wall from start, including both endpoints.
    openings: list[tuple[float, float]] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_wall(self):
        dx, dy = self.end[0] - self.start[0], self.end[1] - self.start[1]
        if (abs(dx) < 1e-9) == (abs(dy) < 1e-9):
            raise ValueError("Walls must be nonzero and axis aligned")
        length = math.hypot(dx, dy)
        previous = 0.0
        for start, end in sorted(self.openings):
            if not 0 <= start < end <= length or start < previous:
                raise ValueError("Openings must fit the wall and not overlap")
            previous = end
        return self


class Layout(StrictModel):
    rooms: list[Room] = Field(min_length=1)
    walls: list[Wall] = Field(default_factory=list)
    overlays: list[Overlay] = Field(default_factory=list)
    notes: list[str] = Field(
        default_factory=list,
        description="Informational explanations; these do not block construction",
    )
    ambiguities: list[str] = Field(
        default_factory=list,
        description="Only unresolved contradictions or missing required information; empty when the design is determinate",
    )

    @model_validator(mode="after")
    def unique_ids(self):
        for items in (self.rooms, self.walls, self.overlays):
            ids = [item.id for item in items]
            if len(set(ids)) != len(ids):
                raise ValueError("Duplicate IDs")
        return self


class Review(StrictModel):
    passed: bool
    issues: list[str]
    summary: str

    @model_validator(mode="after")
    def consistent(self):
        if self.passed and self.issues:
            raise ValueError("A passing review cannot contain issues")
        if not self.passed and not self.issues:
            raise ValueError("A failed review must explain an issue")
        return self
