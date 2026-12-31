"""The route table: METHOD + path pattern -> handler(req).

ROUTES holds (method, compiled regex, handler, pattern). {id} captures a number from the URL, {undo_id} a uuid. To add an endpoint, write a
handler(req) in the matching module and add one line here.
"""

from __future__ import annotations

import re

from . import account, athletes, exports, groups, lifts, notes, profile, programs, progress, reference, undo


def _compile(pattern: str) -> re.Pattern:
    pattern = pattern.replace("{undo_id}", r"(?P<undo_id>[0-9a-fA-F-]{36})")  # a uuid, not a number
    return re.compile("^" + re.sub(r"\{([a-z_]+)\}", r"(?P<\1>\\d+)", pattern) + "/?$")


_ROUTES = [
    # The signed-in coach
    ("GET",    "/me",                         profile.get_me),
    ("PUT",    "/me",                         profile.update_me),
    ("POST",   "/exports/program",            exports.export_program),
    ("POST",   "/exports/data",               exports.export_data),
    ("GET",    "/me/weight-unit",             profile.get_weight_unit),
    ("POST",   "/me/weight-unit",             profile.change_weight_unit),
    ("GET",    "/me/export",                  account.export_me),
    ("DELETE", "/me",                         account.delete_me),
    # Athletes
    ("GET",    "/roster",                     athletes.roster),
    ("GET",    "/athletes",                   athletes.list_athletes),
    ("POST",   "/athletes",                   athletes.create_athlete),
    ("GET",    "/athletes/{id}",              athletes.get_athlete),
    ("PUT",    "/athletes/{id}",              athletes.update_athlete),
    ("DELETE", "/athletes/{id}",              athletes.delete_athlete),
    ("GET",    "/athletes/{id}/export",       account.export_athlete),
    ("GET",    "/athletes/{id}/lifts",        lifts.list_athlete_lifts),
    ("POST",   "/athletes/{id}/lifts",        lifts.create_lift),
    ("GET",    "/athletes/{id}/programs",     programs.list_athlete_programs),
    ("GET",    "/athletes/{id}/progress/body-weight", progress.progress_body_weight),
    ("GET",    "/athletes/{id}/progress/strength",    progress.progress_strength),
    ("GET",    "/athletes/{id}/notes",        notes.list_notes),
    ("POST",   "/athletes/{id}/notes",        notes.create_note),
    ("PUT",    "/notes/{id}",                 notes.update_note),
    ("DELETE", "/notes/{id}",                 notes.delete_note),
    # Reference data
    ("GET",    "/muscle-groups",              reference.list_muscle_groups),
    ("GET",    "/exercises",                  reference.list_exercises),
    # Lifts
    ("GET",    "/lifts/{id}",                 lifts.get_lift),
    ("PUT",    "/lifts/{id}",                 lifts.update_lift),
    ("DELETE", "/lifts/{id}",                 lifts.delete_lift),
    ("POST",   "/lifts/{id}/sets",            lifts.add_set_to_lift),
    ("POST",   "/lifts/{id}/apply",           lifts.apply_program_day),
    ("PUT",    "/lifts/{id}/results",         lifts.save_results),
    ("POST",   "/lifts/{id}/sets/delete",     lifts.delete_sets),
    ("DELETE", "/sets/{id}",                  lifts.delete_set),
    ("POST",   "/sets/{id}/subsets",          lifts.add_subset_to_set),
    ("PUT",    "/subsets/{id}",               lifts.update_subset),
    ("DELETE", "/subsets/{id}",               lifts.delete_subset),
    # Programs
    ("GET",    "/programs",                   programs.list_programs),
    ("POST",   "/programs",                   programs.create_program),
    ("GET",    "/programs/{id}",              programs.get_program),
    ("PUT",    "/programs/{id}",              programs.update_program),
    ("DELETE", "/programs/{id}",              programs.delete_program),
    ("PUT",    "/programs/{id}/athletes",     programs.set_athletes),
    ("POST",   "/programs/{id}/days",         programs.add_program_day),
    ("PUT",    "/program-days/{id}",          programs.update_program_day),
    ("DELETE", "/program-days/{id}",          programs.delete_program_day),
    ("POST",   "/program-days/{id}/sets",     programs.add_program_set),
    ("POST",   "/program-days/{id}/sets/delete", programs.delete_program_sets),
    ("DELETE", "/program-sets/{id}",          programs.delete_program_set),
    ("POST",   "/program-sets/{id}/subsets",  programs.add_program_subset),
    ("PUT",    "/program-subsets/{id}",       programs.update_program_subset),
    ("DELETE", "/program-subsets/{id}",       programs.delete_program_subset),
    # Restoring something just deleted
    ("POST",   "/undo/{undo_id}",             undo.undo),
    # Coach groups
    ("GET",    "/coach-groups",               groups.list_groups),
    ("POST",   "/coach-groups",               groups.create_group),
    ("PUT",    "/coach-groups/{id}",          groups.update_group),
    ("DELETE", "/coach-groups/{id}",          groups.delete_group),
]
ROUTES = [(method, _compile(path), fn, path) for method, path, fn in _ROUTES]
