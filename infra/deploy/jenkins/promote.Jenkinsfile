// pay-core-promote: dev -> staging, or staging -> production. Started by the DEVOPS agent after a human approves.
pipeline {
  agent any
  parameters { choice(name: 'TARGET', choices: ['staging', 'production'], description: 'Environment to release to') }
  options { disableConcurrentBuilds(); buildDiscarder(logRotator(numToKeepStr: '30')) }
  environment {
    DEPLOY_REPO = '/home/ngocnamk3er/workspace/jarvis-all/jarvis-platform-mvp/backend/data/remotes/pay-core-deploy.git'
    CI_SCRIPTS = '/home/ngocnamk3er/workspace/jarvis-all/jarvis-platform-mvp/infra/deploy/jenkins'
    TOOLS = 'pay-gitops-server:1'
  }
  stages {
    stage('Promote (GitOps)') {
      steps {
        script { currentBuild.displayName = "#${env.BUILD_NUMBER} -> ${params.TARGET}" }
        sh '''
          case "$TARGET" in staging) FROM=dev;; production) FROM=staging;; *) echo "bad TARGET"; exit 1;; esac
          RUN="docker run --rm -v $DEPLOY_REPO:/deploy.git -v $CI_SCRIPTS:/ci:ro --user $(id -u):$(id -g) -e HOME=/tmp $TOOLS"
          TAG=$($RUN sh /ci/get-tag.sh "$FROM")
          echo "Promoting $TAG: $FROM -> $TARGET"
          $RUN sh /ci/set-tag.sh "$TARGET" "$TAG" "release: promote $TAG from $FROM to $TARGET (build $BUILD_NUMBER)"
        '''
      }
    }
  }
}
