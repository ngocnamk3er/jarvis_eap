// shop-promote: release one environment from another (FROM -> TO) through GitOps (GitLab shop/shop-deploy). The
// platform starts it when the DEVOPS agent asks for a release that the environment's rules allow (protected ones
// need a person's approval).
pipeline {
  agent any
  parameters {
    string(name: 'FROM', defaultValue: '', description: 'Environment whose version is released')
    string(name: 'TO', defaultValue: '', description: 'Environment to release to')
    string(name: 'TAG', defaultValue: '', description: 'Version (image tag) to release; must be what FROM runs in Git (empty: whatever FROM runs)')
  }
  options { disableConcurrentBuilds(); buildDiscarder(logRotator(numToKeepStr: '30')) }
  environment {
    GITLAB = 'gitlab:8929'
    DEPLOY_PATH = 'shop/shop-deploy'
    CI_SCRIPTS = '/home/ngocnamk3er/workspace/jarvis-all/jarvis-platform-mvp/infra/deploy/jenkins'
    TOOLS = 'pay-gitops-server:1'
  }
  stages {
    stage('Promote (GitOps)') {
      steps {
        script { currentBuild.displayName = "#${env.BUILD_NUMBER} ${params.FROM} -> ${params.TO}" }
        withCredentials([string(credentialsId: 'shop-gitlab-token', variable: 'GL_TOKEN')]) {
          sh '''
            for v in "$FROM" "$TO"; do
              case "$v" in *[!a-z0-9-]*|"") echo "bad environment name: '$v'"; exit 1;; esac
            done
            [ "$FROM" != "$TO" ] || { echo "FROM and TO are the same"; exit 1; }
            export DEPLOY_URL="http://oauth2:$GL_TOKEN@$GITLAB/$DEPLOY_PATH.git"
            RUN="docker run --rm --network citools -e DEPLOY_URL -v $CI_SCRIPTS:/ci:ro --user $(id -u):$(id -g) -e HOME=/tmp $TOOLS"
            CURRENT=$($RUN sh /ci/get-tag.sh "$FROM")
            [ -n "$CURRENT" ] || { echo "$FROM has no version in Git"; exit 1; }
            if [ -n "$TAG" ] && [ "$TAG" != "$CURRENT" ]; then
              echo "$FROM now runs $CURRENT, not $TAG: refusing (approve the new version first)"; exit 1
            fi
            echo "Promoting $CURRENT: $FROM -> $TO"
            $RUN sh /ci/set-tag.sh "$TO" "$CURRENT" "release: promote $CURRENT from $FROM to $TO (build $BUILD_NUMBER)"
          '''
        }
      }
    }
  }
}
