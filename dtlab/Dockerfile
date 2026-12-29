FROM dtlab-runtime:py311-1
WORKDIR /app
LABEL vn.upbase.lab="2c"
LABEL vn.upbase.version="2c-v1"
COPY release.txt /usr/local/share/dt-release.txt
USER 24005:24005
EXPOSE 8000
CMD ["dt-start"]
