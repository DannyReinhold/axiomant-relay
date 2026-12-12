# Build image for the Axiomant harness offline Maven verification.
# Build from the repository root:
#   docker build -f examples/axiomant-harness/Dockerfile -t vernac-build:latest .
FROM eclipse-temurin:25-jdk

RUN apt-get update \
    && apt-get install -y --no-install-recommends maven \
    && rm -rf /var/lib/apt/lists/*

# Pre-populate the offline Maven repository with all project dependencies,
# including the Vernac compiler plugin and runtime.
WORKDIR /build
COPY pom.xml .
COPY src/main/vernac src/main/vernac
RUN mvn -B -Dmaven.repo.local=/opt/maven-repository dependency:go-offline \
    && mvn -B -Dmaven.repo.local=/opt/maven-repository vernac:compile \
    && rm -rf /build

ENV MAVEN_OPTS="-Dmaven.repo.local=/opt/maven-repository"
