"""Prepare a verified recipe candidate against a saved idea and synthetic partition."""
from functools import partial
from hashlib import sha256
import re

from . import checks, datasets, engine, engineering, methods, plan, profiles, scope, study
from .store import coded, digest, read


def prepare(root, db, profile, recipe_path, dataset_id, files, check):
    if "profile_id" not in profile:
        raise coded("request_invalid", "Select an exact saved idea profile and revision.")
    draft = profiles.frame(profile)
    if draft["readiness"] != "review":
        raise coded("open_questions", "Resolve the research choices before generating a recipe: "
                                      + " ".join(draft["brief"]["open_questions"]))

    recipe_dir, path = methods.candidate(recipe_path, root)
    configuration_text = path.read_text(encoding="utf-8")
    config = read(path)
    if not isinstance(config, dict) or not re.fullmatch(r"[a-z][a-z0-9_-]*", str(config.get("id", ""))):
        raise coded("file_invalid", "Supply a recipe configuration with a stable ID.")
    outputs = config.get("outputs")
    if not isinstance(outputs, list) or not outputs or not all(isinstance(item, str) and item.strip() for item in outputs):
        raise coded("file_invalid", "Record the recipe outputs in its configuration.")
    with scope.guard(scope.folder(db), "recipe-review", profile_id=profile["profile_id"], revision=profile["revision"], dataset_id=dataset_id):
        engine.recipe_review_scope(scope.folder(db), profile, config)
    method = profiles.bind_method(config)
    spec = {**profile["research"], "analysis_method": method}
    readiness = profiles.execution_readiness(spec)
    if readiness != "ready":
        raise coded("method_does_not_fit", "The candidate must bind to an installed module and implement the profile's measure and benchmark. "
                                           + readiness)
    module = recipe_dir / (method["module"] + ".py")
    source = module.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
    catalog = datasets.registry(root)
    if catalog.get(dataset_id, {}).get("evidence") != "synthetic":
        raise coded("dataset_unknown", "Verify a candidate using a registered synthetic observation dataset.")
    record = datasets.require_split(db, catalog, dataset_id, "observations")
    datasets.validate_method_split(method, record["rule"], root)
    partition = record["partitions"]["training"]
    rows = datasets.partition_rows(db, partition)
    brief = {**draft["brief"], "analysis_method": method}
    synthetic_order = {"approved": brief, "brief_sha256": digest(brief), "analysis_method": method,
                       "question": brief["question"], "unit": spec["unit"], "risk": spec["risk"],
                       "data_decisions": ["Synthetic training verification"]}
    result = study.analyze(synthetic_order, rows, input_provenance={"observations": datasets.partition_provenance(record, "training")})
    checks.require_reconciled(synthetic_order, rows, result)
    if plan.no_interval(method):
        result = checks.period_result(synthetic_order, rows, result)

    # A private method is reviewed in the Git folder that holds it, together with the catalog that pins it.
    own = recipe_dir != root / "recipes"
    repo = recipe_dir if own else root
    selected = [path.relative_to(repo).as_posix(), module.relative_to(repo).as_posix(), *([methods.CATALOG] if own else []), *files]
    change = engineering.collect_change(repo, selected, check, partial(datasets.require_no_sealed_rows, db, catalog))
    verified = engineering.verify_change(repo, change, methods.check_settings if own else None)
    if path.read_text(encoding="utf-8") != configuration_text or module.read_bytes().replace(b"\r\n", b"\n").decode("utf-8") != source:
        raise coded("method_changed", "The recipe changed during verification. Review the current recipe.")
    return {**verified, "profile_id": profile["profile_id"], "revision": profile["revision"],
            "profile_sha256": profile["profile_sha256"], "implementation_requirements": spec["implementation_requirements"],
            "configuration": config, "configuration_text": configuration_text,
            "configuration_sha256": sha256(configuration_text.encode()).hexdigest(), "configuration_file": selected[0],
            "implementation": source, "implementation_sha256": method["implementation_sha256"],
            "implementation_file": selected[1], "patch_sha256": sha256(verified["patch"].encode()).hexdigest(),
            "analysis_method": method, "synthetic_input": datasets.input_provenance(record["source"], partition),
            "synthetic_result": result}
