import pytest

from memory_engine.core.bridges import Bridge, BridgeSet, parse_bridges
from memory_engine.core.errors import OntologyError
from memory_engine.core.parser import parse_ontology
from memory_engine.core.project import merge_ontologies
from memory_engine.core.schema import schema_for


def _work():
    return parse_ontology({
        "name": "work",
        "id": "https://x/work",
        "default_range": "string",
        "slots": {
            "id": {"identifier": True},
            "name": {"required": True},
            "part_of": {"range": "Epic", "annotations": {"edge": True}},
        },
        "classes": {
            "Epic": {"slots": ["id", "name", "part_of"]},
            "Finding": {"slots": ["id", "name"]},
            "Task": {"slots": ["id", "name", "part_of"]},
        },
    })


def _domain(**extra):
    classes = {"Component": {"slots": ["id", "name"]}, "Bug": {"slots": ["id", "name"]}}
    classes.update(extra)
    return parse_ontology({
        "name": "domain",
        "id": "https://x/domain",
        "default_range": "string",
        "slots": {"id": {"identifier": True}, "name": {"required": True}},
        "classes": classes,
    })


def _bridges(*items, name="links"):
    return BridgeSet(name=name, bridges=tuple(items))


TASK_TO_BUG = Bridge("addresses", "Task", ("Bug",), "This work resolves that bug.")
TASK_TO_COMPONENTS = Bridge("touches", "Task", ("Component", "Bug"))


def test_bridge_adds_an_optional_multivalued_edge_to_the_work_class():
    merged = merge_ontologies("proj", _work(), _domain(), bridges=_bridges(TASK_TO_BUG, TASK_TO_COMPONENTS))
    addresses = merged.classes["Task"].slots["addresses"]
    assert addresses.is_edge and addresses.multivalued and not addresses.required
    assert addresses.any_of == ("dom_Bug",)
    assert merged.classes["Task"].slots["touches"].any_of == ("dom_Component", "dom_Bug")
    assert merged.annotations["bridges"][0] == {
        "name": "addresses", "from": "Task", "to": ["dom_Bug"], "description": "This work resolves that bug.",
    }


def test_work_ontology_is_unchanged_without_bridges():
    merged = merge_ontologies("proj", _work(), _domain())
    assert "addresses" not in merged.classes["Task"].slots
    assert merged.annotations["bridges"] == []
    assert "ADDRESSES" not in schema_for(merged).rel_tables


def test_bridge_is_stored_in_the_relationship_table_of_its_name():
    merged = merge_ontologies("proj", _work(), _domain(), bridges=_bridges(TASK_TO_BUG, TASK_TO_COMPONENTS))
    schema = schema_for(merged)
    assert ("Task", "dom_Bug") in schema.rel_tables["ADDRESSES"].pairs
    assert ("Task", "dom_Component") in schema.rel_tables["TOUCHES"].pairs


def test_bridge_from_unknown_work_class_is_rejected():
    bad = Bridge("addresses", "Ticket", ("Bug",))
    with pytest.raises(OntologyError, match="work ontology has no class `Ticket`"):
        merge_ontologies("proj", _work(), _domain(), bridges=_bridges(bad))


def test_bridge_to_unknown_domain_class_is_rejected():
    bad = Bridge("addresses", "Task", ("Server",))
    with pytest.raises(OntologyError, match="domain ontology has no class `Server`"):
        merge_ontologies("proj", _work(), _domain(), bridges=_bridges(bad))


def test_bridge_to_abstract_domain_class_is_rejected():
    domain = _domain(Base={"abstract": True, "slots": ["id", "name"]})
    with pytest.raises(OntologyError, match="`Base` is abstract"):
        merge_ontologies("proj", _work(), domain, bridges=_bridges(Bridge("addresses", "Task", ("Base",))))


def test_bridge_cannot_reuse_a_slot_of_the_work_class():
    with pytest.raises(OntologyError, match="already has a slot named `part_of`"):
        merge_ontologies("proj", _work(), _domain(), bridges=_bridges(Bridge("part_of", "Task", ("Bug",))))


def test_role_annotations_are_no_longer_accepted():
    with pytest.raises(OntologyError, match="target_role.*no longer supported"):
        parse_ontology({
            "name": "work", "id": "https://x/w", "default_range": "string",
            "slots": {"id": {"identifier": True}, "name": {}},
            "classes": {"Task": {"slots": ["id", "name"], "attributes": {
                "addresses": {"annotations": {"edge": True, "target_role": "finding"}}}}},
        })
    with pytest.raises(OntologyError, match="bridge_role.*no longer supported"):
        _domain(Bad={"slots": ["id", "name"], "annotations": {"bridge_role": "component"}})


def test_bridges_file_shape_is_validated():
    ok = parse_bridges({"bridges": [{"name": "touches", "from": "Task", "to": "Component"}]},
                       name="b", where="b.yaml")
    assert ok.name == "b" and ok.bridges[0].targets == ("Component",)
    cases = [
        ({"bridges": [{"name": "Touches", "from": "Task", "to": ["X"]}]}, "lower_snake_case"),
        ({"bridges": [{"name": "t", "to": ["X"]}]}, "needs `from`"),
        ({"bridges": [{"name": "t", "from": "Task", "to": []}]}, "needs `to`"),
        ({"bridges": [{"name": "t", "from": "Task", "to": ["X", "X"]}]}, "lists a domain class twice"),
        ({"bridges": [{"name": "t", "from": "Task", "to": ["X"], "rel": "y"}]}, "unknown keys: rel"),
        ({"bridges": [{"name": "t", "from": "A", "to": ["X"]}, {"name": "t", "from": "A", "to": ["Y"]}]},
         "repeats the edge"),
        ({"name": "x"}, "needs a `bridges` list"),
        ({"bridges": [], "target": 1}, "unknown keys: target"),
    ]
    for data, message in cases:
        with pytest.raises(OntologyError, match=message):
            parse_bridges(data, name="b", where="b.yaml")


def test_domain_names_are_prefixed_so_common_names_do_not_clash():
    domain = parse_ontology({
        "name": "domain", "id": "https://x/d", "default_range": "string",
        "slots": {"id": {"identifier": True}, "name": {}},
        "classes": {"Task": {"slots": ["id", "name"]}},
    })
    merged = merge_ontologies("proj", _work(), domain)
    assert {"Task", "dom_Task"} <= set(merged.classes)


def test_prefixed_name_clash_is_still_an_error():
    work = parse_ontology({
        "name": "work", "id": "https://x/w", "default_range": "string",
        "slots": {"id": {"identifier": True}, "name": {}},
        "classes": {"dom_Bug": {"slots": ["id", "name"]}},
    })
    with pytest.raises(OntologyError, match="class names clash.*dom_Bug"):
        merge_ontologies("proj", work, _domain())


def test_invalid_prefix_is_rejected():
    with pytest.raises(OntologyError, match="domain prefix"):
        merge_ontologies("proj", _work(), _domain(), prefix="bad-prefix")


def test_domain_edges_enums_and_references_follow_the_prefix():
    domain = parse_ontology({
        "name": "domain", "id": "https://x/d", "default_range": "string",
        "enums": {"Status": {"permissible_values": {
            "open": {"annotations": {"requires": "part_of"}},
            "done": {},
        }}},
        "slots": {
            "id": {"identifier": True},
            "name": {},
            "state": {"range": "Status", "required": True},
            "part_of": {"range": "Component", "annotations": {"edge": True}},
        },
        "classes": {"Component": {"slots": ["id", "name", "state", "part_of"]}},
    })
    merged = merge_ontologies("proj", _work(), domain, bridges=_bridges(Bridge("touches", "Task", ("Component",))))

    component = merged.classes["dom_Component"]
    assert component.slots["dom_part_of"].range == "dom_Component"
    assert component.slots["state"].range == "dom_Status"
    assert "part_of" not in component.slots
    assert merged.enums["dom_Status"].values["open"].annotations["requires"] == "dom_part_of"
    assert merged.containment == "part_of"  # work containment stays the merged containment
    assert "dom_Component" in merged.classes["Task"].slots["touches"].any_of


def test_merged_identifier_must_match():
    other = parse_ontology({
        "name": "domain", "id": "https://x/d", "default_range": "string",
        "slots": {"key": {"identifier": True}},
        "classes": {"Component": {"slots": ["key"]}},
    })
    with pytest.raises(OntologyError, match="identifier"):
        merge_ontologies("proj", _work(), other)


def test_load_project_reads_manifest_bridges_and_merges(tmp_path):
    from memory_engine.core.project import load_project

    (tmp_path / "work.yaml").write_text(
        "id: https://x/w\nname: work\ndefault_range: string\n"
        "slots:\n  id: {identifier: true}\n  name: {}\n"
        "classes:\n  Task: {slots: [id, name]}\n", encoding="utf-8")
    (tmp_path / "domain.yaml").write_text(
        "id: https://x/d\nname: domain\ndefault_range: string\n"
        "slots:\n  id: {identifier: true}\n  name: {}\n"
        "classes:\n  Component: {slots: [id, name]}\n", encoding="utf-8")
    (tmp_path / "links.yaml").write_text(
        "name: payments-links\nbridges:\n  - {name: targets, from: Task, to: [Component]}\n", encoding="utf-8")
    manifest = tmp_path / "payments.yaml"
    manifest.write_text(
        "name: payments\nwork: work.yaml\ndomain: domain.yaml\ndomain_prefix: area\nbridges: links.yaml\n",
        encoding="utf-8")

    ontology = load_project(manifest)
    assert ontology.name == "payments"
    assert {"Task", "area_Component"} <= set(ontology.classes)
    assert ontology.classes["Task"].slots["targets"].any_of == ("area_Component",)
    assert ontology.annotations["modules"]["domain_prefix"] == "area"


def test_bundled_bridges_resolve_by_name(tmp_path):
    from memory_engine.config import bundled_bridges, load_manifest

    assert "workgraph-architecture" in bundled_bridges()
    manifest = tmp_path / "p.yaml"
    manifest.write_text("name: p\ndomain: architecture\nbridges: workgraph-architecture\n", encoding="utf-8")
    assert load_manifest(manifest).bridges == bundled_bridges()["workgraph-architecture"]


def test_unknown_bridges_name_is_rejected(tmp_path):
    from memory_engine.config import load_manifest

    manifest = tmp_path / "p.yaml"
    manifest.write_text("name: p\ndomain: architecture\nbridges: nope\n", encoding="utf-8")
    with pytest.raises(OntologyError, match="bundled bridge set"):
        load_manifest(manifest)


def test_settings_project_mode_excludes_ontology(tmp_path, monkeypatch):
    from memory_engine.config import Settings

    manifest = tmp_path / "p.yaml"
    manifest.write_text("name: p\ndomain: architecture\nwork: workgraph\n", encoding="utf-8")
    monkeypatch.delenv("MEMORY_PROJECT", raising=False)
    monkeypatch.delenv("MEMORY_ONTOLOGY", raising=False)

    settings = Settings.from_env(project=manifest)
    assert settings.project_path == manifest.resolve()
    assert settings.ontology_path is None

    with pytest.raises(ValueError, match="either --ontology or --project"):
        Settings.from_env("workgraph", project=manifest)


def test_bare_domain_class_name_resolves_to_prefixed_class():
    merged = merge_ontologies("proj", _work(), _domain())
    assert merged.get_class("Component").name == "dom_Component"
    assert merged.get_class("dom_Component").name == "dom_Component"
    assert merged.get_class("task").name == "Task"  # work classes are never prefixed


def test_exact_name_wins_over_prefixed_match():
    work = parse_ontology({
        "name": "work", "id": "https://x/w", "default_range": "string",
        "slots": {"id": {"identifier": True}, "name": {}},
        "classes": {"Component": {"slots": ["id", "name"]}},
    })
    merged = merge_ontologies("proj", work, _domain())
    assert merged.get_class("Component").name == "Component"


def test_project_skill_is_self_contained(tmp_path):
    from memory_engine.core.project import load_project
    from memory_engine.core.skill import build_project_skill

    (tmp_path / "work.yaml").write_text(
        "id: https://x/w\nname: work\ndefault_range: string\n"
        "slots:\n  id: {identifier: true}\n  name: {}\n"
        "classes:\n  Task: {slots: [id, name]}\n", encoding="utf-8")
    (tmp_path / "domain.yaml").write_text(
        "id: https://x/d\nname: domain\ndefault_range: string\n"
        "slots:\n  id: {identifier: true}\n  name: {}\n"
        "classes:\n  Component: {slots: [id, name]}\n", encoding="utf-8")
    (tmp_path / "links.yaml").write_text(
        "bridges:\n  - {name: targets, from: Task, to: [Component], description: This work changes that component.}\n",
        encoding="utf-8")
    manifest = tmp_path / "payments.yaml"
    manifest.write_text("name: payments\nwork: work.yaml\ndomain: domain.yaml\nbridges: links.yaml\n", encoding="utf-8")

    out = build_project_skill(manifest, tmp_path / "skills" / "payments-memory")
    assert (out / "references" / "work.yaml").is_file()
    assert (out / "references" / "domain.yaml").is_file()
    assert (out / "references" / "bridges.yaml").is_file()
    assert "MEMORY_PROJECT" in (out / "scripts" / "mem").read_text()
    assert "MEMORY_ONTOLOGY" not in (out / "scripts" / "mem").read_text().replace("unset MEMORY_ONTOLOGY", "")
    text = (out / "SKILL.md").read_text()
    assert "## Work and domain" in text
    assert "`targets` from `Task` to `dom_Component`: This work changes that component." in text
    assert "references/bridges.yaml" in text

    # the copied manifest is self-contained: it loads on its own, from the skill directory
    copied = load_project(out / "references" / "project.yaml")
    assert {"Task", "dom_Component"} <= set(copied.classes)
    assert copied.classes["Task"].slots["targets"].any_of == ("dom_Component",)


def test_project_without_bridges_says_so(tmp_path):
    from memory_engine.core.skill import build_project_skill

    (tmp_path / "work.yaml").write_text(
        "id: https://x/w\nname: work\ndefault_range: string\n"
        "slots:\n  id: {identifier: true}\n  name: {}\n"
        "classes:\n  Task: {slots: [id, name]}\n", encoding="utf-8")
    (tmp_path / "domain.yaml").write_text(
        "id: https://x/d\nname: domain\ndefault_range: string\n"
        "slots:\n  id: {identifier: true}\n  name: {}\n"
        "classes:\n  Component: {slots: [id, name]}\n", encoding="utf-8")
    manifest = tmp_path / "payments.yaml"
    manifest.write_text("name: payments\nwork: work.yaml\ndomain: domain.yaml\n", encoding="utf-8")
    out = build_project_skill(manifest, tmp_path / "skills" / "payments-memory")
    assert not (out / "references" / "bridges.yaml").exists()
    assert "No bridges are defined for this project." in (out / "SKILL.md").read_text()


def test_standalone_ontology_has_no_project_section(tmp_path):
    from memory_engine.core.skill import build_skill

    src = tmp_path / "work.yaml"
    src.write_text(
        "id: https://x/w\nname: work\ndefault_range: string\n"
        "slots:\n  id: {identifier: true}\n  name: {}\n"
        "classes:\n  Task:\n    slots: [id, name]\n",
        encoding="utf-8")
    out = build_skill(src, tmp_path / "skills" / "work-memory")
    assert "## Work and domain" not in (out / "SKILL.md").read_text()


def _manifest_with_db(tmp_path, db_line, name="payments.yaml"):
    (tmp_path / "work.yaml").write_text(
        "id: https://x/w\nname: work\ndefault_range: string\n"
        "slots:\n  id: {identifier: true}\n  name: {}\n"
        "classes:\n  Task: {slots: [id, name]}\n", encoding="utf-8")
    (tmp_path / "domain.yaml").write_text(
        "id: https://x/d\nname: domain\ndefault_range: string\n"
        "slots:\n  id: {identifier: true}\n  name: {}\n"
        "classes:\n  Component: {slots: [id, name], }\n",
        encoding="utf-8")
    manifest = tmp_path / "project" / name
    manifest.parent.mkdir(exist_ok=True)
    manifest.write_text(f"name: payments\nwork: ../work.yaml\ndomain: ../domain.yaml\n{db_line}", encoding="utf-8")
    return manifest


def test_manifest_db_resolves_next_to_the_manifest(tmp_path):
    from memory_engine.config import load_manifest

    manifest = _manifest_with_db(tmp_path, "db: ./memory/payments.lbdb\n")
    assert load_manifest(manifest).db == str((manifest.parent / "memory" / "payments.lbdb").resolve())


def test_manifest_db_absolute_and_memory_are_kept(tmp_path):
    from memory_engine.config import load_manifest

    absolute = tmp_path / "abs.lbdb"
    assert load_manifest(_manifest_with_db(tmp_path, f"db: {absolute}\n")).db == str(absolute)
    assert load_manifest(_manifest_with_db(tmp_path, 'db: ":memory:"\n')).db == ":memory:"


def test_manifest_db_must_be_a_path(tmp_path):
    import pytest

    from memory_engine.config import load_manifest
    from memory_engine.core.errors import OntologyError

    with pytest.raises(OntologyError, match="`db`"):
        load_manifest(_manifest_with_db(tmp_path, "db: [1, 2]\n"))


def test_database_precedence_flag_then_manifest_then_data_dir(tmp_path, monkeypatch):
    from memory_engine.config import Settings, default_db_path

    manifest = _manifest_with_db(tmp_path, "db: ./payments.lbdb\n")
    monkeypatch.delenv("MEMORY_DB_PATH", raising=False)
    monkeypatch.delenv("MEMORY_PROJECT", raising=False)
    monkeypatch.delenv("MEMORY_ONTOLOGY", raising=False)

    assert Settings.from_env(project=manifest).db_path == str((manifest.parent / "payments.lbdb").resolve())

    monkeypatch.setenv("MEMORY_DB_PATH", str(tmp_path / "env.lbdb"))
    assert Settings.from_env(project=manifest).db_path == str(tmp_path / "env.lbdb")

    assert Settings.from_env(project=manifest, db_path=tmp_path / "flag.lbdb").db_path == str(tmp_path / "flag.lbdb")

    monkeypatch.delenv("MEMORY_DB_PATH")
    no_db = _manifest_with_db(tmp_path, "", name="plain.yaml")
    assert Settings.from_env(project=no_db).db_path is None  # the data-dir default applies later
    assert default_db_path("payments").name == "payments.lbdb"


def test_project_skill_copy_carries_the_resolved_database_path(tmp_path, monkeypatch):
    import yaml

    from memory_engine.config import load_manifest
    from memory_engine.core.skill import build_project_skill

    manifest = _manifest_with_db(tmp_path, "db: ./payments.lbdb\n")
    out = build_project_skill(manifest, tmp_path / "skills" / "payments-memory")
    copied = yaml.safe_load((out / "references" / "project.yaml").read_text())
    assert copied["db"] == str((manifest.parent / "payments.lbdb").resolve())

    monkeypatch.chdir(tmp_path)  # loading the copy from elsewhere gives the same database path
    assert load_manifest(out / "references" / "project.yaml").db == copied["db"]


def test_work_only_manifest_is_a_project_named_after_itself(tmp_path):
    from memory_engine.core.identity import identity_of
    from memory_engine.core.project import load_project

    manifest = tmp_path / "shop.yaml"
    manifest.write_text("name: shop\nwork: workgraph\n", encoding="utf-8")
    ontology = load_project(manifest)
    assert ontology.name == "shop"
    assert "WorkItem" in ontology.classes and not any(c.startswith("dom_") for c in ontology.classes)
    assert identity_of(ontology)["kind"] == "project"
    assert identity_of(ontology)["domain"] is None


def test_work_only_manifest_cannot_declare_bridges(tmp_path):
    from memory_engine.config import load_manifest

    manifest = tmp_path / "shop.yaml"
    manifest.write_text("name: shop\nbridges: workgraph-architecture\n", encoding="utf-8")
    with pytest.raises(OntologyError, match="has `bridges` but no `domain`"):
        load_manifest(manifest)
