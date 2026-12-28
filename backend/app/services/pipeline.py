"""The pipeline a Dev project is made with: how it is tested and built (the context below) and with CD the base of the
GitOps repository. With the platform's own CI (ci_kind "builtin", services/builder.py) that is all. With Jenkins it also
becomes Jenkinsfiles in the code repository and Jenkins jobs that read them from there (pipeline from SCM, always from
the default branch):

Three jobs, named on the creation form:
- <mr_job>: tests one commit of a merge request and posts the result on it as GitLab commit status "jenkins-ci".
  The platform starts it for every new merge request head (services/mr_ci.py); no GitLab webhook is needed, which a
  Developer token could not create. Its Jenkinsfile comes from the default branch, so a merge request cannot change
  how it is tested.
- <ci_job>: after each merge (the platform starts it with the merge commit): test, build the image and, with CD, push
  it (ArgoCD; with Docker it stays on this machine) and point the environments deployed by CI at it in the GitOps
  repository (ArgoCD, or with Docker the platform's services/docker_cd.py, rolls it out).
- <promote_job> (with CD): release one environment's version to another.

The files reach the repository through a merge request ("Add CI pipeline") that a maintainer merges: the platform's
token is a Developer's and never pushes to the protected default branch.
"""
from __future__ import annotations

import re
from html import escape
from typing import Any
from urllib.parse import quote

import httpx

JENKINSFILES = {"ci": "Jenkinsfile", "mr": "jenkins/mr.Jenkinsfile", "promote": "jenkins/promote.Jenkinsfile"}
PIPELINE_BRANCH = "jarvis/ci-pipeline"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


class PipelineError(Exception):
    pass


# ------------------------------------------------------------------------------------------------- what to write

def _groovy(s: str) -> str:
    """A Groovy single-quoted string literal."""
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def context(key: str, vcs: dict[str, str], ci: dict[str, str], cd: dict[str, str] | None,
            values: dict[str, str]) -> dict[str, Any]:
    """Everything the files and jobs are made from (nothing secret). Raises PipelineError. ci: the CI tool's values,
    with "kind" (builtin | jenkins)."""
    base = vcs["base_url"].rstrip("/")
    seen = (values.get("jenkins_gitlab_url") or base).rstrip("/")
    jenkins = (ci.get("kind") or "jenkins") == "jenkins"
    ctx: dict[str, Any] = {
        "key": key.lower(), "gitlab_url": base, "jenkins_gitlab_url": seen, "ci_kind": "jenkins" if jenkins else "builtin",
        "app_path": vcs["project_path"].strip("/"), "branch": vcs.get("default_branch") or "main",
        "credential_id": f"{key.lower()}-gitlab", "jenkins_url": ci["url"].rstrip("/") if jenkins else "",
        "mr_job": (values.get("mr_job") or f"{key.lower()}-mr-ci") if jenkins else "",
        "ci_job": ci["ci_job"] if jenkins else "",
        "promote_job": "", "test_image": values.get("test_image") or "python:3.13-slim",
        "test_command": values.get("test_command") or "true", "dockerfile": values.get("dockerfile") or "Dockerfile",
        "image": f"{key.lower()}-app", "app_name": key.lower(), "has_cd": bool(cd),
        "cd_kind": ((cd or {}).get("kind") or "argocd") if cd else "",
        "registry": "", "registry_pull": "", "deploy_path": "", "deploy_repo": "", "app_port": 0, "health_path": "",
    }
    if cd:
        repo = cd["gitops_repo"].strip().removesuffix(".git").rstrip("/")
        if "://" not in repo:  # a repository on this machine (tests): Jenkins is given the path as it is
            deploy_path, deploy_repo = repo, cd["gitops_repo"].strip()
        elif repo.startswith(base + "/"):
            deploy_path = repo[len(base) + 1:]
            deploy_repo = f"{seen}/{deploy_path}.git"
        else:
            raise PipelineError("The generated pipeline needs the GitOps repository on the same GitLab as the code "
                                f"({base}/...)")
        port = values.get("app_port") or "8080"
        if not port.isdigit() or not 0 < int(port) < 65536:
            raise PipelineError("Port the app listens on: a number from 1 to 65535")
        ctx.update(promote_job=cd["promote_job"] if jenkins else "", deploy_path=deploy_path, deploy_repo=deploy_repo,
                   registry=(values.get("registry") or "").rstrip("/"),
                   registry_pull=(values.get("registry_pull") or "").rstrip("/"),
                   app_port=int(port), health_path="/" + (values.get("health_path") or "health").lstrip("/"))
        if ctx["cd_kind"] == "docker":  # built on the Docker that runs it: nothing to push or pull
            ctx.update(registry="", registry_pull="")
        elif not ctx["registry"] or not ctx["registry_pull"]:
            raise PipelineError("A deploying pipeline needs both image registry addresses")
    if not jenkins:
        return ctx
    for job in ("mr_job", "ci_job", "promote_job"):
        if ctx[job] and not NAME_RE.match(ctx[job]):
            raise PipelineError(f"'{ctx[job]}' is not a Jenkins job name (letters, digits, . _ -)")
    if len({ctx["mr_job"], ctx["ci_job"], ctx["promote_job"]} - {""}) < (3 if cd else 2):
        raise PipelineError("The Jenkins jobs need three different names")
    return ctx


_CHECKOUT = '''        withCredentials([usernamePassword(credentialsId: env.CREDENTIAL, usernameVariable: 'GL_USER', passwordVariable: 'GL_TOKEN')]) {
          sh \'\'\'
            rm -rf src
            git clone -q "$(echo "$GITLAB" | sed "s#://#://oauth2:$GL_TOKEN@#")/$APP_PATH.git" src
            cd src && git remote set-url origin "$GITLAB/$APP_PATH.git"
            git checkout -q "${COMMIT:-HEAD}"
            git rev-parse --short=7 HEAD > ../TAG
            git log -1 --format='%h  %an: %s'
          \'\'\'
        }'''

_TEST = '''    stage('Test') {
      steps {
        sh \'\'\'
          # the workspace is mounted into the test container (from the Jenkins container when Jenkins runs in Docker)
          if [ -f /.dockerenv ]; then VOL="--volumes-from $(hostname)"; else VOL="-v $WORKSPACE:$WORKSPACE"; fi
          docker run --rm --network=host $VOL -w "$WORKSPACE/src" --user "$(id -u):$(id -g)" -e HOME=/tmp \\\\
            "$TEST_IMAGE" sh -c "$TEST_CMD"
        \'\'\'
      }
    }'''

_SET_TAG = '''            set_tag() {  # set_tag <environment> <tag> <message>: point overlays/<environment> at <tag>, push
              for attempt in 1 2 3; do
                rm -rf gitops && git clone -q "$DEPLOY_URL" gitops
                f="overlays/$1/kustomization.yaml"
                [ -f "gitops/$f" ] || { echo "no environment $1 (overlays/$1 is missing)"; return 1; }
                sed -i -E "s/^( *newTag: ).*/\\\\1\\\\"$2\\\\"/; s/^( *- APP_VERSION=).*/\\\\1$2/" "gitops/$f"
                git -C gitops add "$f"
                if git -C gitops diff --cached --quiet; then echo "$1 already runs $2"; return 0; fi
                git -C gitops -c user.name=jenkins -c user.email=jenkins@jarvis.local commit -qm "$3"
                if git -C gitops push -q origin HEAD:main; then echo "GitOps: $1 -> $2 ($ROLLOUT rolls it out)"; return 0; fi
                echo "push rejected (attempt $attempt), starting again from the new tip"
              done
              return 1
            }'''


def _env_block(ctx: dict[str, Any], extra: dict[str, str]) -> str:
    vals = {"GITLAB": ctx["jenkins_gitlab_url"], "APP_PATH": ctx["app_path"], "CREDENTIAL": ctx["credential_id"],
            **extra}
    return "  environment {\n" + "".join(f"    {k} = {_groovy(v)}\n" for k, v in vals.items()) + "  }"


def _mr_file(ctx: dict[str, Any]) -> str:
    return f"""// {ctx['mr_job']}: tests one commit of a merge request of {ctx['app_path']} and posts the result on it as GitLab
// commit status "jenkins-ci" (the merge request shows it; the platform and the REVIEWER agent wait for it). The platform
// starts it for every new merge request head. This file is always read from {ctx['branch']}, so a merge request cannot
// change how it is tested. Made by Jarvis with the project; change it through a merge request.
pipeline {{
  agent any
  parameters {{
    string(name: 'SHA', defaultValue: '', description: 'Commit to test')
    string(name: 'BRANCH', defaultValue: '', description: 'Its branch (for the build name)')
  }}
  options {{ skipDefaultCheckout(); timeout(time: 15, unit: 'MINUTES'); buildDiscarder(logRotator(numToKeepStr: '50')) }}
{_env_block(ctx, {"APP_PATH_ENC": quote(ctx["app_path"], safe=""), "TEST_IMAGE": ctx["test_image"],
                  "TEST_CMD": ctx["test_command"]})}
  stages {{
    stage('Checkout') {{
      steps {{
        script {{
          if (!(params.SHA ==~ /[0-9a-f]{{7,40}}/)) {{ error('SHA: the commit to test') }}
          env.COMMIT = params.SHA
          currentBuild.displayName = "#${{env.BUILD_NUMBER}} ${{params.BRANCH}} ${{params.SHA.take(7)}}"
        }}
{_CHECKOUT}
        script {{ reportStatus('running') }}
      }}
    }}
{_TEST}
  }}
  post {{
    success {{ script {{ reportStatus('success') }} }}
    failure {{ script {{ reportStatus('failed') }} }}
    aborted {{ script {{ reportStatus('canceled') }} }}
  }}
}}

// Best effort: the test result decides the build, not whether GitLab took the status.
def reportStatus(String state) {{
  withCredentials([usernamePassword(credentialsId: env.CREDENTIAL, usernameVariable: 'GL_USER', passwordVariable: 'GL_TOKEN')]) {{
    sh \"\"\"
      curl -sf -o /dev/null -X POST -H "PRIVATE-TOKEN: \\$GL_TOKEN" \\\\
        "\\$GITLAB/api/v4/projects/\\$APP_PATH_ENC/statuses/\\$COMMIT" \\\\
        --data-urlencode "state=${{state}}" --data-urlencode "name=jenkins-ci" --data-urlencode "target_url=\\$BUILD_URL" \\\\
        || echo "could not post status ${{state}}"
    \"\"\"
  }}
}}
"""


def _ci_file(ctx: dict[str, Any]) -> str:
    extra = {"TEST_IMAGE": ctx["test_image"], "TEST_CMD": ctx["test_command"], "DOCKERFILE": ctx["dockerfile"],
             "IMAGE": ctx["image"]}
    if ctx["has_cd"]:
        extra.update(**({"REGISTRY": ctx["registry"]} if ctx["registry"] else {}), DEPLOY_REPO=ctx["deploy_repo"],
                     ROLLOUT=rollout_by(ctx))
    build = '''    stage('Build image') {
      steps {
        sh \'\'\'
          TAG=$(cat TAG)
          docker build --network=host -q -f "src/$DOCKERFILE" -t "$IMAGE:$TAG" "src/$(dirname "$DOCKERFILE")"
        \'\'\'
      }
    }'''
    deploy = ""
    if ctx["has_cd"] and ctx["registry"]:
        build = '''    stage('Build & push image') {
      steps {
        sh \'\'\'
          TAG=$(cat TAG)
          docker build --network=host -q -f "src/$DOCKERFILE" -t "$REGISTRY/$IMAGE:$TAG" "src/$(dirname "$DOCKERFILE")"
          docker push -q "$REGISTRY/$IMAGE:$TAG"
        \'\'\'
      }
    }'''
    if ctx["has_cd"]:
        deploy = f'''
    stage('Deploy (GitOps)') {{
      steps {{
        withCredentials([usernamePassword(credentialsId: env.CREDENTIAL, usernameVariable: 'GL_USER', passwordVariable: 'GL_TOKEN')]) {{
          sh \'\'\'
            TAG=$(cat TAG)
            DEPLOY_URL="$(echo "$DEPLOY_REPO" | sed "s#://#://oauth2:$GL_TOKEN@#")"
{_SET_TAG}
            for ENV_NAME in $(echo "$DEPLOY_ENVS" | tr ',' ' '); do
              case "$ENV_NAME" in *[!a-z0-9-]*|"") echo "bad environment name: $ENV_NAME"; exit 1;; esac
              set_tag "$ENV_NAME" "$TAG" "ci: deploy $TAG to $ENV_NAME"
            done
          \'\'\'
        }}
      }}
    }}'''
    deploys = ((" Then it pushes the image and points" if ctx["registry"] else " Then it points") +
               " the environments deployed by CI at it in\n// "
               f"{ctx['deploy_path']} ({rollout_by(ctx)} rolls it out).") if ctx["has_cd"] else ""
    params = "    string(name: 'GIT_SHA', defaultValue: '', description: 'Commit to build (empty: tip of " \
             f"{ctx['branch']})')\n"
    if ctx["has_cd"]:
        params += ("    string(name: 'DEPLOY_ENVS', defaultValue: '', description: 'Comma-separated environments to "
                   "deploy the build to (the platform passes the ones deployed by CI)')\n")
    return f"""// {ctx['ci_job']}: after every merge to {ctx['branch']} of {ctx['app_path']} (the platform starts it with the merge
// commit), or by hand: test and build the image.{deploys}
// Made by Jarvis with the project; change it through a merge request.
pipeline {{
  agent any
  parameters {{
{params}  }}
  options {{ skipDefaultCheckout(); disableConcurrentBuilds(); buildDiscarder(logRotator(numToKeepStr: '30')) }}
{_env_block(ctx, extra)}
  stages {{
    stage('Checkout') {{
      steps {{
        script {{ env.COMMIT = params.GIT_SHA }}
{_CHECKOUT}
        script {{ currentBuild.displayName = "#${{env.BUILD_NUMBER}} " + readFile('TAG').trim() }}
      }}
    }}
{_TEST}
{build}{deploy}
  }}
}}
"""


def _promote_file(ctx: dict[str, Any]) -> str:
    return f"""// {ctx['promote_job']}: release one environment's version to another (FROM -> TO) through GitOps ({ctx['deploy_path']}).
// The platform starts it when the DEVOPS agent asks for a release the environment's rules allow (protected ones need a
// person's approval). Made by Jarvis with the project; change it through a merge request.
pipeline {{
  agent any
  parameters {{
    string(name: 'FROM', defaultValue: '', description: 'Environment whose version is released')
    string(name: 'TO', defaultValue: '', description: 'Environment to release to')
    string(name: 'TAG', defaultValue: '', description: 'Version (image tag) to release; must be what FROM runs (empty: whatever FROM runs)')
  }}
  options {{ skipDefaultCheckout(); disableConcurrentBuilds(); buildDiscarder(logRotator(numToKeepStr: '30')) }}
{_env_block(ctx, {"DEPLOY_REPO": ctx["deploy_repo"], "ROLLOUT": rollout_by(ctx)})}
  stages {{
    stage('Promote (GitOps)') {{
      steps {{
        script {{ currentBuild.displayName = "#${{env.BUILD_NUMBER}} ${{params.FROM}} -> ${{params.TO}}" }}
        withCredentials([usernamePassword(credentialsId: env.CREDENTIAL, usernameVariable: 'GL_USER', passwordVariable: 'GL_TOKEN')]) {{
          sh \'\'\'
            for v in "$FROM" "$TO"; do
              case "$v" in *[!a-z0-9-]*|"") echo "bad environment name: '$v'"; exit 1;; esac
            done
            [ "$FROM" != "$TO" ] || {{ echo "FROM and TO are the same"; exit 1; }}
            DEPLOY_URL="$(echo "$DEPLOY_REPO" | sed "s#://#://oauth2:$GL_TOKEN@#")"
{_SET_TAG}
            rm -rf gitops && git clone -q "$DEPLOY_URL" gitops
            CURRENT=$(sed -n -E 's/^ *newTag: "?([0-9a-z-]+)"?/\\\\1/p' "gitops/overlays/$FROM/kustomization.yaml")
            [ -n "$CURRENT" ] || {{ echo "$FROM has no version in Git"; exit 1; }}
            if [ -n "$TAG" ] && [ "$TAG" != "$CURRENT" ]; then
              echo "$FROM now runs $CURRENT, not $TAG: refusing (approve the new version first)"; exit 1
            fi
            echo "Promoting $CURRENT: $FROM -> $TO"
            set_tag "$TO" "$CURRENT" "release: promote $CURRENT from $FROM to $TO (build $BUILD_NUMBER)"
          \'\'\'
        }}
      }}
    }}
  }}
}}
"""


def is_builtin(ctx: dict[str, Any]) -> bool:
    return ctx.get("ci_kind") == "builtin"


def rollout_by(ctx_or_cfg: dict[str, Any]) -> str:
    """Who makes the environments match the GitOps repository: ArgoCD, or with Docker the platform."""
    kind = ctx_or_cfg.get("cd_kind") or ctx_or_cfg.get("cd") or "argocd"
    return "the platform's Docker deployer" if kind == "docker" else "ArgoCD"


def render(ctx: dict[str, Any]) -> dict[str, str]:
    """The Jenkinsfiles for the code repository, by path (none with the platform's own CI)."""
    if is_builtin(ctx):
        return {}
    files = {JENKINSFILES["ci"]: _ci_file(ctx), JENKINSFILES["mr"]: _mr_file(ctx)}
    if ctx["has_cd"]:
        files[JENKINSFILES["promote"]] = _promote_file(ctx)
    return files


def gitops_base(ctx: dict[str, Any]) -> dict[str, str]:
    """base/ of the GitOps repository (each environment's overlay patches the replicas, port and image tag)."""
    app, port = ctx["app_name"], ctx["app_port"]
    return {
        "base/kustomization.yaml": "apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\n"
                                   "resources: [deployment.yaml, service.yaml]\n",
        "base/deployment.yaml": f"""# Made by Jarvis with the project. Each environment is an overlay (overlays/<name>) that the platform manages.
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {app}
  labels: {{app: {app}}}
spec:
  replicas: 1
  selector:
    matchLabels: {{app: {app}}}
  template:
    metadata:
      labels: {{app: {app}}}
    spec:
      containers:
        - name: {app}
          image: {ctx['image']}
          ports: [{{containerPort: {port}}}]
          envFrom: [{{configMapRef: {{name: app-config}}}}]
          readinessProbe:
            httpGet: {{path: {ctx['health_path']}, port: {port}}}
            periodSeconds: 3
          resources:
            requests: {{cpu: 20m, memory: 32Mi}}
            limits: {{memory: 256Mi}}
""",
        "base/service.yaml": f"""apiVersion: v1
kind: Service
metadata:
  name: {app}
spec:
  type: NodePort
  selector: {{app: {app}}}
  ports:
    - port: 80
      targetPort: {port}
""",
    }


def jobs(ctx: dict[str, Any]) -> list[dict[str, str]]:
    """The Jenkins jobs: name, what it does, the Jenkinsfile it reads. With the platform's own CI: its builds."""
    if is_builtin(ctx):
        out = [{"name": "MR test", "what": f"tests every merge request head in {ctx['test_image']}; status "
                                           "jarvis-ci on the merge request", "file": ""},
               {"name": "CI", "what": "after each merge: test, build the image" + (
                   (", push it" if ctx["registry"] else "") + ", deploy" if ctx["has_cd"] else ""), "file": ""}]
        if ctx["has_cd"]:
            out.append({"name": "Release", "what": "sets one environment's version in another's overlay "
                                                   "(when DEVOPS releases)", "file": ""})
        return out
    out = [{"name": ctx["mr_job"], "what": "tests every merge request head", "file": JENKINSFILES["mr"]},
           {"name": ctx["ci_job"], "what": "after each merge: test, build" + (
               (", push, deploy" if ctx["registry"] else ", deploy") if ctx["has_cd"] else ""),
            "file": JENKINSFILES["ci"]}]
    if ctx["has_cd"]:
        out.append({"name": ctx["promote_job"], "what": "releases one environment to another",
                    "file": JENKINSFILES["promote"]})
    return out


def _params(script: str) -> list[tuple[str, str, str]]:
    return re.findall(r"string\(name: '([^']*)', defaultValue: '([^']*)', description: '([^']*)'\)", script)


def job_xml(ctx: dict[str, Any], job: dict[str, str], script: str) -> str:
    """A pipeline job that reads its Jenkinsfile from the default branch of the code repository."""
    params = "".join(
        "<hudson.model.StringParameterDefinition><name>{}</name><description>{}</description>"
        "<defaultValue>{}</defaultValue><trim>true</trim></hudson.model.StringParameterDefinition>".format(
            escape(n), escape(d), escape(v)) for n, v, d in _params(script))
    props = (f"<hudson.model.ParametersDefinitionProperty><parameterDefinitions>{params}</parameterDefinitions>"
             "</hudson.model.ParametersDefinitionProperty>") if params else ""
    url = f"{ctx['jenkins_gitlab_url']}/{ctx['app_path']}.git"
    return f"""<?xml version='1.1' encoding='UTF-8'?>
<flow-definition plugin="workflow-job">
  <description>{escape(job['name'] + ': ' + job['what'] + ' (made by Jarvis; the pipeline is ' + job['file'] + ' in ' + ctx['app_path'] + ')')}</description>
  <keepDependencies>false</keepDependencies>
  <properties>{props}</properties>
  <definition class="org.jenkinsci.plugins.workflow.cps.CpsScmFlowDefinition" plugin="workflow-cps">
    <scm class="hudson.plugins.git.GitSCM" plugin="git">
      <configVersion>2</configVersion>
      <userRemoteConfigs><hudson.plugins.git.UserRemoteConfig><url>{escape(url)}</url><credentialsId>{escape(ctx['credential_id'])}</credentialsId></hudson.plugins.git.UserRemoteConfig></userRemoteConfigs>
      <branches><hudson.plugins.git.BranchSpec><name>*/{escape(ctx['branch'])}</name></hudson.plugins.git.BranchSpec></branches>
      <doGenerateSubmoduleConfigurations>false</doGenerateSubmoduleConfigurations>
      <submoduleCfg class="empty-list"/>
      <extensions/>
    </scm>
    <scriptPath>{escape(job['file'])}</scriptPath>
    <lightweight>true</lightweight>
  </definition>
  <disabled>false</disabled>
</flow-definition>
"""


def credential_xml(ctx: dict[str, Any], token: str) -> str:
    return f"""<com.cloudbees.plugins.credentials.impl.UsernamePasswordCredentialsImpl>
  <scope>GLOBAL</scope>
  <id>{escape(ctx['credential_id'])}</id>
  <description>{escape('GitLab token of project ' + ctx['key'].upper() + ' (made by Jarvis)')}</description>
  <username>oauth2</username>
  <password>{escape(token)}</password>
</com.cloudbees.plugins.credentials.impl.UsernamePasswordCredentialsImpl>
"""


# ------------------------------------------------------------------------------------------------- Jenkins

async def _jenkins(method: str, url: str, auth: str, **kw: Any) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            return await client.request(method, url, headers={"Authorization": auth, **kw.pop("headers", {})}, **kw)
    except httpx.HTTPError as exc:
        raise PipelineError(f"Jenkins unreachable: {exc}") from exc


async def check_jenkins(url: str, auth: str) -> str:
    r = await _jenkins("GET", f"{url}/whoAmI/api/json", auth)
    if r.status_code in (401, 403):
        raise PipelineError(f"Jenkins refused the user and API token (HTTP {r.status_code})")
    if r.status_code != 200:
        raise PipelineError(f"Jenkins answered HTTP {r.status_code}")
    me = r.json()
    if me.get("anonymous") or not me.get("authenticated"):
        raise PipelineError("Jenkins did not accept the user and API token")
    return me.get("name") or "?"


async def job_exists(url: str, auth: str, name: str) -> bool:
    return (await _jenkins("GET", f"{url}/job/{quote(name)}/api/json?tree=name", auth)).status_code == 200


async def put_credential(url: str, auth: str, ctx: dict[str, Any], token: str) -> str:
    store = f"{url}/credentials/store/system/domain/_"
    xml = {"content": credential_xml(ctx, token), "headers": {"Content-Type": "application/xml"}}
    r = await _jenkins("POST", f"{store}/credential/{quote(ctx['credential_id'])}/config.xml", auth, **xml)
    if r.status_code == 200:
        return "updated"
    r = await _jenkins("POST", f"{store}/createCredentials", auth, **xml)
    if r.status_code not in (200, 201, 302):
        raise PipelineError(f"Jenkins did not take the credential {ctx['credential_id']} (HTTP {r.status_code})")
    return "created"


async def put_job(url: str, auth: str, name: str, xml: str) -> str:
    body = {"content": xml, "headers": {"Content-Type": "application/xml"}}
    if await job_exists(url, auth, name):
        r = await _jenkins("POST", f"{url}/job/{quote(name)}/config.xml", auth, **body)
        verb = "updated"
    else:
        r = await _jenkins("POST", f"{url}/createItem", auth, params={"name": name}, **body)
        verb = "created"
    if r.status_code not in (200, 201, 302):
        raise PipelineError(f"Jenkins did not take job {name} (HTTP {r.status_code}): {r.text[:200]}")
    return verb


async def start_build(url: str, auth: str, job: str, params: dict[str, str]) -> None:
    r = await _jenkins("POST", f"{url}/job/{quote(job)}/buildWithParameters", auth, params=params)
    if r.status_code not in (200, 201):
        raise PipelineError(f"Jenkins did not start {job} (HTTP {r.status_code})")
