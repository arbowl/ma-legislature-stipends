"""Convert 2023-2024_member_roles_raw.json (House Committee Book format) to the
three raw pipeline files and the initial sessions/members.json.

Usage:
    python -m ingest.convert_committee_book [--input PATH] [--session-id ID]

Outputs (relative to repo root):
    data/raw/2023-2024/members_raw.json
    data/raw/2023-2024/leadership_raw.json
    data/raw/2023-2024/committee_roles_raw.json
    data/sessions/2023-2024/members.json  (without distance — run enrich_distance next)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Name helpers
# ---------------------------------------------------------------------------

_SUFFIXES = {"jr.", "jr", "sr.", "sr", "ii", "iii", "iv", "v", "esq.", "esq"}


def _strip_suffixes(parts: list[str]) -> list[str]:
    while parts and parts[-1].lower().rstrip(".") in _SUFFIXES:
        parts = parts[:-1]
    return parts


def _strip_middle_initials(name: str) -> str:
    """Remove tokens like 'J.' (single letter + period) for name matching."""
    parts = name.split()
    return (
        " ".join(p for p in parts if not (len(p) == 2 and p.endswith(".")))
        .lower()
        .strip()
    )


def _first_last(name: str) -> str:
    """Reduce to 'firstname lastname' for broader fallback matching.
    Strips suffixes, then keeps only the first and last remaining tokens."""
    parts = _strip_suffixes(name.split())
    if len(parts) <= 1:
        return name.lower().strip()
    return f"{parts[0]} {parts[-1]}".lower()


def _display_name(raw_name: str) -> str:
    """Produce a shortened display name: strip middle initials and suffixes."""
    parts = _strip_suffixes(raw_name.split())
    cleaned = [p for p in parts if not (len(p) == 2 and p.endswith("."))]
    return " ".join(cleaned)


def _generate_member_id(name: str, existing_ids: set[str]) -> str:
    """Generate a [F][M][L][digit] member_id from a full name.

    Strips trailing suffixes (Jr., III, etc.) then:
      - F = first char of first token (first name)
      - M = first char of second token if 3+ tokens, else '_'
      - L = first char of last token (last name)
    Increments digit (0–9) until no collision with existing_ids.
    """
    parts = _strip_suffixes(name.split())
    if not parts:
        raise ValueError(f"Cannot parse name: {name!r}")
    first = parts[0][0].upper()
    last = parts[-1][0].upper()
    middle = parts[1][0].upper() if len(parts) >= 3 else "_"
    base = f"{first}{middle}{last}"
    for digit in range(10):
        candidate = f"{base}{digit}"
        if candidate not in existing_ids:
            return candidate
    raise ValueError(f"No available ID for {name!r} with base {base}")


# ---------------------------------------------------------------------------
# Committee catalog lookup
# ---------------------------------------------------------------------------


def _build_committee_name_index() -> dict[str, str]:
    """Return {lowercase_committee_name: external_id} from the catalog."""
    from config.committee_catalog import _COMMITTEES  # type: ignore[attr-defined]

    index: dict[str, str] = {}
    for c in _COMMITTEES:
        if c.external_ids:
            index[c.name.lower()] = c.external_ids[0]
    return index


# ---------------------------------------------------------------------------
# Core conversion
# ---------------------------------------------------------------------------


def convert(
    input_path: Path,
    session_id: str,
    existing_members_path: Path,
    raw_out_dir: Path,
    sessions_out_dir: Path,
) -> None:
    with input_path.open(encoding="utf-8") as f:
        source = json.load(f)

    # Build lookup from 2025-2026 members: normalized_name → full member record
    with existing_members_path.open(encoding="utf-8") as f:
        existing = json.load(f)
    existing_id_set: set[str] = {m["member_id"] for m in existing["members"]}
    name_to_existing: dict[str, dict] = {
        _strip_middle_initials(m["name"]): m for m in existing["members"]
    }

    committee_index = _build_committee_name_index()

    # --- pass 1: resolve or generate member_ids ---
    members_raw: list[dict] = []
    members_session: list[dict] = []
    name_to_id: dict[str, str] = {}  # raw_name → member_id
    norm_name_to_id: dict[str, str] = {}  # _strip_middle_initials(raw_name) → member_id
    first_last_to_id: dict[str, str] = (
        {}
    )  # "firstname lastname" → member_id (broadest fallback)
    generated_ids: list[str] = []

    for member in source["members"]:
        raw_name: str = member["name"]
        norm = _strip_middle_initials(raw_name)
        existing_record = name_to_existing.get(norm)

        if existing_record:
            member_id = existing_record["member_id"]
        else:
            member_id = _generate_member_id(raw_name, existing_id_set)
            existing_id_set.add(member_id)
            generated_ids.append(f"  {member_id}: {raw_name}")

        name_to_id[raw_name] = member_id
        norm_name_to_id[_strip_middle_initials(raw_name)] = member_id
        first_last_to_id[_first_last(raw_name)] = member_id
        chamber = member["chamber"].lower()
        district = member.get("district", "")
        party = member.get("party", "")
        display = _display_name(raw_name)

        members_raw.append(
            {
                "member_id": member_id,
                "name": display,
                "chamber": chamber,
                "raw_district": district,
                "party": party,
                "profile_url": f"https://malegislature.gov/Legislators/Profile/{member_id}",
            }
        )
        members_session.append(
            {
                "member_id": member_id,
                "name": display,
                "chamber": chamber,
                "district": district,
                "party": party,
            }
        )

    # --- pass 2: leadership_raw ---
    leadership_raw: list[dict] = []

    def _add_leadership(entries: list[dict], chamber: str) -> None:
        for entry in entries:
            raw_name = entry["name"]
            member_id = name_to_id.get(raw_name)
            if member_id is None:
                # Try normalized name (handles "Cynthia S. Creem" vs "Cynthia Stone Creem")
                member_id = norm_name_to_id.get(_strip_middle_initials(raw_name))
            if member_id is None:
                # Broadest fallback: first + last name only
                member_id = first_last_to_id.get(_first_last(raw_name))
            if member_id is None:
                # Leadership-only entry not in members list — look up or generate
                norm = _strip_middle_initials(raw_name)
                existing_record = name_to_existing.get(norm)
                if existing_record:
                    member_id = existing_record["member_id"]
                else:
                    member_id = _generate_member_id(raw_name, existing_id_set)
                    existing_id_set.add(member_id)
                    generated_ids.append(f"  {member_id}: {raw_name} [leadership-only]")
                name_to_id[raw_name] = member_id
                # Also add to members so session_loader doesn't reject the role assignment
                display = _display_name(raw_name)
                district = entry.get("district", "")
                party = entry.get("party", "")
                members_raw.append(
                    {
                        "member_id": member_id,
                        "name": display,
                        "chamber": chamber,
                        "raw_district": district,
                        "party": party,
                        "profile_url": f"https://malegislature.gov/Legislators/Profile/{member_id}",
                    }
                )
                members_session.append(
                    {
                        "member_id": member_id,
                        "name": display,
                        "chamber": chamber,
                        "district": district,
                        "party": party,
                    }
                )
            district = entry.get("district", "")
            party = entry.get("party", "")
            leadership_raw.append(
                {
                    "member_id": member_id,
                    "chamber": chamber,
                    "raw_title": entry["role"],
                    "raw_district_party": f"{district} ({party})" if district else "",
                }
            )

    _add_leadership(source.get("senate_leadership", []), "senate")
    _add_leadership(source.get("house_leadership", []), "house")

    # --- pass 3: committee_roles_raw ---
    committee_roles_raw: list[dict] = []
    skipped_committees: set[str] = set()

    for member in source["members"]:
        raw_name = member["name"]
        member_id = name_to_id[raw_name]
        for committee_entry in member.get("committees", []):
            committee_name: str = committee_entry["committee"]
            raw_role: Optional[str] = committee_entry.get("role")
            if not raw_role or raw_role.lower() == "member":
                continue  # only chair/vice-chair roles matter
            ext_id = committee_index.get(committee_name.lower())
            if ext_id is None:
                skipped_committees.add(committee_name)
                continue
            committee_roles_raw.append(
                {
                    "member_id": member_id,
                    "session_id": "193rd",
                    "committee_external_id": ext_id,
                    "committee_name": committee_name,
                    "raw_role_label": raw_role,
                }
            )

    # --- write outputs ---
    raw_out_dir.mkdir(parents=True, exist_ok=True)
    sessions_out_dir.mkdir(parents=True, exist_ok=True)

    (raw_out_dir / "members_raw.json").write_text(
        json.dumps(members_raw, indent=2), encoding="utf-8"
    )
    (raw_out_dir / "leadership_raw.json").write_text(
        json.dumps(leadership_raw, indent=2), encoding="utf-8"
    )
    (raw_out_dir / "committee_roles_raw.json").write_text(
        json.dumps(committee_roles_raw, indent=2), encoding="utf-8"
    )
    (sessions_out_dir / "members.json").write_text(
        json.dumps(
            {"session_id": session_id, "members": members_session},
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    print(f"Wrote {len(members_raw)} members to members_raw.json")
    print(f"Wrote {len(leadership_raw)} leadership entries to leadership_raw.json")
    print(
        f"Wrote {len(committee_roles_raw)} committee role entries to committee_roles_raw.json"
    )
    print(f"Wrote {len(members_session)} members to sessions/{session_id}/members.json")

    if generated_ids:
        print(
            f"\nWARNING: {len(generated_ids)} members not found in 2025-2026 — generated new IDs:"
        )
        print("\n".join(generated_ids))
        print(
            "Verify these IDs against malegislature.gov before treating results as authoritative."
        )

    if skipped_committees:
        print(
            f"\nSkipped {len(skipped_committees)} committee names not in catalog (no stipend):"
        )
        for name in sorted(skipped_committees):
            print(f"  {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("2023-2024_member_roles_raw.json"),
        help="Source JSON file (default: 2023-2024_member_roles_raw.json)",
    )
    parser.add_argument(
        "--session-id",
        default="2023-2024",
        help="Session ID to use for output paths (default: 2023-2024)",
    )
    parser.add_argument(
        "--existing-members",
        type=Path,
        default=Path("data/sessions/2025-2026/members.json"),
        help="Path to a sessions members.json to look up existing member IDs",
    )
    args = parser.parse_args()
    convert(
        input_path=args.input,
        session_id=args.session_id,
        existing_members_path=args.existing_members,
        raw_out_dir=Path("data/raw") / args.session_id,
        sessions_out_dir=Path("data/sessions") / args.session_id,
    )


if __name__ == "__main__":
    main()
