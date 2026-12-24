// shop-mr-ci: tests every pushed commit of shop/shop-demo (GitLab push webhook) and posts the result on the commit as
// status "jenkins-ci". GitLab shows it on the merge request; the platform reads it (CI of an MR) and the REVIEWER
// agent waits for it. Started by hand, it tests SHA.
pipeline {
  agent any
  parameters { string(name: 'SHA', defaultValue: '', description: 'Commit to test (set by the webhook otherwise)') }
  options { timeout(time: 10, unit: 'MINUTES'); buildDiscarder(logRotator(numToKeepStr: '50')) }
  environment {
    GITLAB = 'gitlab:8929'
    APP_PATH = 'shop/shop-demo'
    APP_PATH_ENC = 'shop%2Fshop-demo'
  }
  stages {
    stage('Checkout') {
      steps {
        script {
          env.COMMIT = env.gitlabAfter ?: params.SHA
          if (!env.COMMIT || env.COMMIT ==~ /0+/) { error('No commit to test (branch deleted?)') }
          currentBuild.displayName = "#${env.BUILD_NUMBER} ${env.gitlabSourceBranch ?: ''} ${env.COMMIT.take(7)}"
        }
        withCredentials([string(credentialsId: 'shop-gitlab-token', variable: 'GL_TOKEN')]) {
          sh '''
            rm -rf src
            git clone -q "http://oauth2:$GL_TOKEN@$GITLAB/$APP_PATH.git" src
            cd src && git remote set-url origin "http://$GITLAB/$APP_PATH.git" && git checkout -q "$COMMIT"
            git log -1 --format='%h  %an: %s'
          '''
        }
        script { reportStatus('running') }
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
  }
  post {
    success { script { reportStatus('success') } }
    failure { script { if (env.COMMIT) { reportStatus('failed') } } }
    aborted { script { if (env.COMMIT) { reportStatus('canceled') } } }
  }
}

// Best effort: the test result decides the build, not whether GitLab took the status.
def reportStatus(String state) {
  withCredentials([string(credentialsId: 'shop-gitlab-token', variable: 'GL_TOKEN')]) {
    sh """
      curl -sf -o /dev/null -X POST -H "PRIVATE-TOKEN: \$GL_TOKEN" \
        "http://\$GITLAB/api/v4/projects/\$APP_PATH_ENC/statuses/\$COMMIT" \
        --data-urlencode "state=${state}" --data-urlencode "name=jenkins-ci" --data-urlencode "target_url=\$BUILD_URL" \
        || echo "could not post status ${state} (a Developer token cannot mark commits of the protected main; MR branches are fine)"
    """
  }
}
