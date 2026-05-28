from flask import Flask
from flask_cors import CORS
from flask_socketio import SocketIO
from config import Config

socketio = SocketIO(cors_allowed_origins="*")


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    CORS(app)
    socketio.init_app(app)

    # Register API blueprints
    from api.auth import auth_bp
    from api.normal import normal_bp
    from api.tp import tp_bp
    from api.taper import taper_bp
    from api.pp import pp_bp
    from api.rfm import rfm_bp
    from api.rotation import rotation_bp

    app.register_blueprint(auth_bp, url_prefix='/api/auth')
    app.register_blueprint(normal_bp, url_prefix='/api/normal')
    app.register_blueprint(tp_bp, url_prefix='/api/tp')
    app.register_blueprint(taper_bp, url_prefix='/api/taper')
    app.register_blueprint(pp_bp, url_prefix='/api/pp')
    app.register_blueprint(rfm_bp, url_prefix='/api/rfm')
    app.register_blueprint(rotation_bp, url_prefix='/api/rotation')

    return app


if __name__ == '__main__':
    app = create_app()
    socketio.run(app, host='0.0.0.0', port=5000, debug=False, allow_unsafe_werkzeug=True)
