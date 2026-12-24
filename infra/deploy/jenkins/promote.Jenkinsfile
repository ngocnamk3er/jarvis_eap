// pay-core-promote: release one environment from another (FROM -> TO) through GitOps. The platform starts it when the
// DEVOPS agent asks for a release that the environment's rules allow (protected ones need a person's approval).
pipeline {
  agent any
  parameters {
    string(name: 'FROM', defaultValue: '', description: 'Environment whose version is released')
    string(name: 'TO', defaultValue: '', description: 'Environment to release to')
    string(name: 'TAG', defaultValue: '', description: 'Version (image tag) to release; must be what FROM runs in Git (empty: whatever FROM runs)')
  }
  options { disableConcurrentBuilds(); buildDiscarder(logRotator(numToKeepStr: '30')) }
  environment {
    DEPLOY_REPO = '/home/ngocnamk3er/workspace/jarvis-all/jarvis-platform-mvp/backend/data/remotes/pay-core-deploy.git'
    CI_SCRIPTS = '/home/ngocnamk3er/workspace/jarvis-all/jarvis-platform-mvp/infra/deploy/jenkins'
    TOOLS = 'pay-gitops-server:1'
  }
  stages {
    stage('Promote (GitOps)') {
      steps {
        script { currentBuild.displayName = "#${env.BUILD_NUMBER} ${params.FROM} -> ${params.TO}" }
        sh '''
          for v in "$FROM" "$TO"; do
            case "$v" in *[!a-z0-9-]*|"") echo "bad environment name: '$v'"; exit 1;; esac
          done
          [ "$FROM" != "$TO" ] || { echo "FROM and TO are the same"; exit 1; }
          RUN="docker run --rm -v $DEPLOY_REPO:/deploy.git -v $CI_SCRIPTS:/ci:ro --user $(id -u):$(id -g) -e HOME=/tmp $TOOLS"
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
