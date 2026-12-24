// shop-ci: after every merge to main of shop/shop-demo (the platform starts it with the merge commit), or by hand:
// test, build and push the image, then point the environments deployed by CI at it (a commit to GitLab
// shop/shop-deploy; ArgoCD rolls it out).
pipeline {
  agent any
  parameters {
    string(name: 'GIT_SHA', defaultValue: '', description: 'Commit to build (empty: tip of main)')
    string(name: 'DEPLOY_ENVS', defaultValue: '', description: 'Comma-separated environments to deploy the build to (the platform passes the ones marked "deployed by CI")')
  }
  options { disableConcurrentBuilds(); buildDiscarder(logRotator(numToKeepStr: '30')) }
  environment {
    GITLAB = 'gitlab:8929'
    APP_PATH = 'shop/shop-demo'
    DEPLOY_PATH = 'shop/shop-deploy'
    CI_SCRIPTS = '/home/ngocnamk3er/workspace/jarvis-all/jarvis-platform-mvp/infra/deploy/jenkins'
    REGISTRY = '127.0.0.1:5001'
    IMAGE = 'shop-app'
    TOOLS = 'pay-gitops-server:1'
  }
  stages {
    stage('Checkout') {
      steps {
        withCredentials([string(credentialsId: 'shop-gitlab-token', variable: 'GL_TOKEN')]) {
          sh '''
            rm -rf src
            git clone -q "http://oauth2:$GL_TOKEN@$GITLAB/$APP_PATH.git" src
            cd src && git remote set-url origin "http://$GITLAB/$APP_PATH.git"
            if [ -n "$GIT_SHA" ]; then git checkout -q "$GIT_SHA"; fi
            git rev-parse --short=7 HEAD > ../TAG
            git log -1 --format='%h  %an: %s'
          '''
        }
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
          docker build --network=host -q -t "$REGISTRY/$IMAGE:$TAG" src
          docker push -q "$REGISTRY/$IMAGE:$TAG"
        '''
      }
    }
    stage('Deploy (GitOps)') {
      steps {
        withCredentials([string(credentialsId: 'shop-gitlab-token', variable: 'GL_TOKEN')]) {
          sh '''
            TAG=$(cat TAG)
            export DEPLOY_URL="http://oauth2:$GL_TOKEN@$GITLAB/$DEPLOY_PATH.git"
            for ENV_NAME in $(echo "$DEPLOY_ENVS" | tr ',' ' '); do
              case "$ENV_NAME" in *[!a-z0-9-]*|"") echo "bad environment name: $ENV_NAME"; exit 1;; esac
              docker run --rm --network citools -e DEPLOY_URL -v "$CI_SCRIPTS:/ci:ro" --user "$(id -u):$(id -g)" -e HOME=/tmp $TOOLS \\
                sh /ci/set-tag.sh "$ENV_NAME" "$TAG" "ci: deploy $TAG to $ENV_NAME"
            done
          '''
        }
      }
    }
  }
}
