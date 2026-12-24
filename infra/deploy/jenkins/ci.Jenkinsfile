// pay-core-ci: after every merge to main (the platform starts it), or by hand.
pipeline {
  agent any
  parameters {
    string(name: 'GIT_SHA', defaultValue: '', description: 'Commit to build (empty: tip of main)')
    string(name: 'DEPLOY_ENVS', defaultValue: 'dev', description: 'Comma-separated environments to deploy the build to (the platform passes the ones marked "deployed by CI")')
  }
  options { disableConcurrentBuilds(); buildDiscarder(logRotator(numToKeepStr: '30')) }
  environment {
    APP_REPO = '/home/ngocnamk3er/workspace/jarvis-all/jarvis-platform-mvp/backend/data/remotes/proj_pay_core.git'
    DEPLOY_REPO = '/home/ngocnamk3er/workspace/jarvis-all/jarvis-platform-mvp/backend/data/remotes/pay-core-deploy.git'
    CI_SCRIPTS = '/home/ngocnamk3er/workspace/jarvis-all/jarvis-platform-mvp/infra/deploy/jenkins'
    REGISTRY = '127.0.0.1:5001'
    TOOLS = 'pay-gitops-server:1'
  }
  stages {
    stage('Checkout') {
      steps {
        sh '''
          rm -rf src
          docker run --rm --volumes-from "$(hostname)" -v "$APP_REPO:/src.git:ro" -w "$WORKSPACE" --user "$(id -u):$(id -g)" $TOOLS git clone -q /src.git src
          cd src
          if [ -n "$GIT_SHA" ]; then git checkout -q "$GIT_SHA"; fi
          git rev-parse --short=7 HEAD > ../TAG
          git log -1 --format='%h  %an: %s'
        '''
        script { currentBuild.displayName = "#${env.BUILD_NUMBER} " + readFile('TAG').trim() }
      }
    }
    stage('Test') {
      steps {
        sh '''
          docker run --rm --network=host --volumes-from "$(hostname)" -w "$WORKSPACE/src" --user "$(id -u):$(id -g)" \
            -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 python:3.13-slim \
            sh -c 'pip install -q --disable-pip-version-check --target /tmp/pt pytest && PYTHONPATH=/tmp/pt python -m pytest -q -p no:cacheprovider'
        '''
      }
    }
    stage('Build & push image') {
      steps {
        sh '''
          TAG=$(cat TAG)
          docker build --network=host -q -t "$REGISTRY/pay-refunds:$TAG" src
          docker push -q "$REGISTRY/pay-refunds:$TAG"
        '''
      }
    }
    stage('Deploy (GitOps)') {
      steps {
        sh '''
          TAG=$(cat TAG)
          for ENV_NAME in $(echo "$DEPLOY_ENVS" | tr ',' ' '); do
            case "$ENV_NAME" in *[!a-z0-9-]*|"") echo "bad environment name: $ENV_NAME"; exit 1;; esac
            docker run --rm -v "$DEPLOY_REPO:/deploy.git" -v "$CI_SCRIPTS:/ci:ro" --user "$(id -u):$(id -g)" -e HOME=/tmp $TOOLS \\
              sh /ci/set-tag.sh "$ENV_NAME" "$TAG" "ci: deploy $TAG to $ENV_NAME"
          done
        '''
      }
    }
  }
}
