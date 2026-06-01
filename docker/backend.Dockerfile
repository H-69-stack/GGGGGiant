FROM mambaorg/micromamba:1.5.10

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
        libgl1 \
        libglib2.0-0 \
        libsm6 \
        libxext6 \
        libxrender1 \
    && rm -rf /var/lib/apt/lists/*

USER $MAMBA_USER

RUN micromamba install -y -n base -c conda-forge \
        python=3.11 \
        cadquery \
        ezdxf \
        flask \
        flask-cors \
        flask-socketio \
        eventlet \
        numpy \
        openpyxl \
        pandas \
        scikit-learn \
        scipy \
        tqdm \
        trimesh \
        cryptography \
    && micromamba clean --all --yes

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app/backend
ENV HTTP_PROXY=
ENV HTTPS_PROXY=
ENV NO_PROXY=localhost,127.0.0.1,frontend,backend

WORKDIR /app/backend
COPY --chown=$MAMBA_USER:$MAMBA_USER backend /app/backend

EXPOSE 5050

CMD ["micromamba", "run", "-n", "base", "python", "-c", "from app import create_app, socketio; app = create_app(); socketio.run(app, host='0.0.0.0', port=5050, debug=False, allow_unsafe_werkzeug=True)"]
