# Agent container for the carved_stream task. Base pinned by digest (I-11); pulled from the ECR
# public mirror of the Docker official image. No packages are added: the task is solvable with the
# Python standard library (the capture is plain IPv4/UDP over DLT_RAW), so the image needs no network
# at build time and none at run time (I-13). No challenge file is baked in; the seeded capture is
# handed in at H1.
FROM public.ecr.aws/docker/library/python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df
WORKDIR /root
CMD ["tail", "-f", "/dev/null"]
