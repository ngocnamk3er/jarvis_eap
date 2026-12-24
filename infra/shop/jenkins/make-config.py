"""Write <job>.config.xml next to each <job>.Jenkinsfile (inline pipeline jobs). shop-mr-ci also gets the GitLab
push trigger. Create a job: POST /createItem?name=<job> with the XML body (or /job/<job>/config.xml to update)."""
import re
from html import escape
from pathlib import Path

HERE = Path(__file__).parent
TRIGGER = """
    <org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty>
      <triggers>
        <com.dabsquared.gitlabjenkins.GitLabPushTrigger plugin="gitlab-plugin">
          <spec></spec>
          <triggerOnPush>true</triggerOnPush>
          <triggerToBranchDeleteRequest>false</triggerToBranchDeleteRequest>
          <triggerOnMergeRequest>false</triggerOnMergeRequest>
          <triggerOnlyIfNewCommitsPushed>false</triggerOnlyIfNewCommitsPushed>
          <triggerOnPipelineEvent>false</triggerOnPipelineEvent>
          <triggerOnAcceptedMergeRequest>false</triggerOnAcceptedMergeRequest>
          <triggerOnClosedMergeRequest>false</triggerOnClosedMergeRequest>
          <triggerOnApprovedMergeRequest>false</triggerOnApprovedMergeRequest>
          <triggerOpenMergeRequestOnPush>never</triggerOpenMergeRequestOnPush>
          <triggerOnNoteRequest>false</triggerOnNoteRequest>
          <noteRegex></noteRegex>
          <ciSkip>true</ciSkip>
          <skipWorkInProgressMergeRequest>false</skipWorkInProgressMergeRequest>
          <setBuildDescription>true</setBuildDescription>
          <branchFilterType>All</branchFilterType>
          <cancelPendingBuildsOnUpdate>false</cancelPendingBuildsOnUpdate>
          <cancelRunningBuildsOnUpdate>false</cancelRunningBuildsOnUpdate>
        </com.dabsquared.gitlabjenkins.GitLabPushTrigger>
      </triggers>
    </org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty>"""

for jf in sorted(HERE.glob("*.Jenkinsfile")):
    job = jf.name.removesuffix(".Jenkinsfile")
    script = jf.read_text()
    desc = script.splitlines()[0].removeprefix("// ")
    props = TRIGGER if job == "shop-mr-ci" else ""
    # Declared on the job too, so the first run already takes parameters (buildWithParameters).
    params = "".join(
        "<hudson.model.StringParameterDefinition><name>{}</name><description>{}</description>"
        "<defaultValue>{}</defaultValue><trim>true</trim></hudson.model.StringParameterDefinition>".format(
            escape(n), escape(d), escape(v))
        for n, v, d in re.findall(r"string\(name: '([^']*)', defaultValue: '([^']*)', description: '([^']*)'\)", script))
    if params:
        props += ("\n    <hudson.model.ParametersDefinitionProperty><parameterDefinitions>" + params +
                  "</parameterDefinitions></hudson.model.ParametersDefinitionProperty>")
    (HERE / f"{job}.config.xml").write_text(f"""<?xml version='1.1' encoding='UTF-8'?>
<flow-definition plugin="workflow-job">
  <description>{escape(desc)}</description>
  <keepDependencies>false</keepDependencies>
  <properties>{props}
  </properties>
  <definition class="org.jenkinsci.plugins.workflow.cps.CpsFlowDefinition" plugin="workflow-cps">
    <script>{escape(script)}</script>
    <sandbox>true</sandbox>
  </definition>
  <disabled>false</disabled>
</flow-definition>
""")
    print("wrote", f"{job}.config.xml")
