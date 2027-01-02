"""Render the GitOps sources declared by the Contabo root."""

import json
import re
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

import jsonschema
import kubernetes_validate
import yaml


def read_yaml(path):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def documents(text):
    return [doc for doc in yaml.safe_load_all(text) if doc is not None]


def render(*args, values=None):
    result = subprocess.run(args, input=values, stdout=subprocess.PIPE, encoding="utf-8", check=True)
    return documents(result.stdout)


def local_path(path):
    resolved = Path(path).resolve(strict=True)
    resolved.relative_to(Path.cwd())
    return resolved


def render_helm(source, name, namespace, version, refs, checkout=Path.cwd()):
    helm = source.get("helm", {})
    unsupported = helm.keys() - {"releaseName", "skipCrds", "valueFiles", "values", "valuesObject"}
    if unsupported:
        raise ValueError(f"{name}: unsupported Helm options {sorted(unsupported)}")

    flags = ["--namespace", namespace, "--kube-version", version]
    if not helm.get("skipCrds"):
        flags.append("--include-crds")
    if "chart" in source:
        repo = source["repoURL"].rstrip("/")
        chart = source["chart"]
        flags.extend(["--version", source["targetRevision"]])
        if repo.startswith(("https://", "http://")):
            flags.extend(["--repo", repo])
        else:
            chart = f"oci://{repo.removeprefix('oci://')}/{chart}"
    else:
        chart = local_path(checkout / source["path"])
        chart.relative_to(checkout)

    for file in helm.get("valueFiles", []):
        if file.startswith("$"):
            ref, path = file[1:].split("/", 1)
            values_path = local_path(refs[ref] / path)
            values_path.relative_to(refs[ref])
            flags.extend(["-f", values_path])
        elif "chart" not in source:
            flags.extend(["-f", local_path(chart / file)])
        else:
            raise ValueError(f"{name}: use a local Git ref for remote chart values")
    values = json.dumps(helm["valuesObject"]) if "valuesObject" in helm else helm.get("values", "")
    return render("helm", "template", helm.get("releaseName", name), chart, *flags, "-f", "-", values=values)


def render_source(source, name, namespace, version, refs, checkout=Path.cwd()):
    options = source.get("directory", {})
    if "plugin" in source or source.get("kustomize") or options.keys() - {"recurse"}:
        raise ValueError(f"{name}: unsupported source overrides")
    if "chart" in source or "helm" in source:
        return render_helm(source, name, namespace, version, refs, checkout)

    directory = local_path(source["path"])
    if any((directory / f).exists() for f in ("kustomization.yaml", "kustomization.yml", "Kustomization")):
        return render("kubectl", "kustomize", directory)
    if (directory / "Chart.yaml").exists():
        return render_helm(source, name, namespace, version, refs)
    pattern = "**/*" if options.get("recurse") else "*"
    return [doc for f in sorted(directory.glob(pattern)) if f.suffix in {".yaml", ".yml", ".json"}
            for doc in documents(local_path(f).read_text(encoding="utf-8"))]


def render_application(app, root, version):
    with ExitStack() as stack:
        return render_sources(app, root, version, stack)


def checkout_source(repo, branch, path, stack):
    directory = Path(stack.enter_context(TemporaryDirectory(dir=Path.cwd())))
    git = ["git", "-C", directory]
    if re.fullmatch(r"[a-f0-9]{40}", branch):
        subprocess.run(git + ["init", "--quiet"], check=True, timeout=90)
        subprocess.run(git + ["sparse-checkout", "set", path], check=True, timeout=90)
        subprocess.run(git + ["fetch", "--quiet", "--depth=1", repo, branch], check=True, timeout=90)
        subprocess.run(git + ["checkout", "--quiet", "FETCH_HEAD"], check=True, timeout=90)
    else:
        subprocess.run(["git", "clone", "--quiet", "--depth=1", "--branch", branch, "--sparse", repo, directory],
                       check=True, timeout=90)
        subprocess.run(git + ["sparse-checkout", "set", path], check=True, timeout=90)
    return directory


def values_checkout(source, stack):
    repo, branch = source["repoURL"], source["targetRevision"]
    platform = re.fullmatch(r"https://github\.com/panixida-infrastructure/[a-z0-9-]+\.git", repo) and branch == "main"
    application = re.fullmatch(
        r"https://github\.com/(tactical-heroes/(api|admin)|panixida-templates/dotnet-backend-template)\.git", repo
    ) and branch in {"main", "development"}
    if not (platform or application) or source.keys() != {"repoURL", "targetRevision", "ref"}:
        raise ValueError("Unsupported external Helm values source")
    return checkout_source(repo, branch, "deploy/helm", stack)


def render_sources(app, root, version, stack):
    name, spec = app["metadata"]["name"], app["spec"]
    if app["kind"] == "Chart" and app["apiVersion"] == "helm.k0sproject.io/v1beta1":
        source = {
            "repoURL": spec["repository"]["url"],
            "chart": spec["chartName"].split("/", 1)[1],
            "targetRevision": spec["version"],
            "helm": {"values": spec.get("values", "")},
        }
        return render_helm(source, name, spec["namespace"], version, {})
    if app["kind"] != "Application":
        raise ValueError(f"Unsupported root entry: {app['kind']}/{name}")

    sources = spec["sources"] if "sources" in spec else [spec["source"]]
    refs, charts = {}, {}
    for source in sources:
        if "chart" not in source:
            if (source["repoURL"], source["targetRevision"]) != (root["repoURL"], root["targetRevision"]):
                if "ref" in source:
                    refs[source["ref"]] = values_checkout(source, stack)
                elif (source["repoURL"] == "https://github.com/panixida-infrastructure/ci-cd.git"
                      and re.fullmatch(r"main|[a-f0-9]{40}", source["targetRevision"])
                      and source.get("path") == "charts/application"
                      and source.keys() == {"repoURL", "targetRevision", "path", "helm"}):
                    charts[source["repoURL"]] = checkout_source(
                        source["repoURL"], source["targetRevision"], source["path"], stack
                    )
                else:
                    raise ValueError(f"{name}: unsupported external Git source")
                continue
            if "ref" in source:
                refs[source["ref"]] = Path.cwd()

    result = []
    for source in sources:
        if "ref" in source and "path" not in source and "chart" not in source:
            continue
        checkout = charts.get(source["repoURL"], Path.cwd())
        resources = render_source(source, name, spec["destination"]["namespace"], version, refs, checkout)
        if not resources:
            raise ValueError(f"{name}: source produced no manifests")
        result.extend(resources)
    return result


def validate_schemas(resources, version):
    schemas = {
        (f"{doc['spec']['group']}/{v['name']}", doc["spec"]["names"]["kind"]): v["schema"]["openAPIV3Schema"]
        for doc in resources if doc["kind"] == "CustomResourceDefinition"
        for v in doc["spec"]["versions"] if v["served"]
    }
    for doc in resources:
        key = doc["apiVersion"], doc["kind"]
        name = doc["metadata"]["name"]
        try:
            if key in schemas:
                jsonschema.Draft4Validator(schemas[key]).validate(doc)
            else:
                kubernetes_validate.validate(doc, version, strict=True)
        except kubernetes_validate.SchemaNotFoundError:
            raise ValueError(f"{key[1]}/{name}: missing schema for {key[0]}") from None
        except jsonschema.ValidationError as error:
            path = ".".join(map(str, error.path))
            raise ValueError(f"{key[1]}/{name} {path}: {error.message}") from None
