from db_import.routes import main, settings, files, csv_tools, imports


def register_blueprints(app):
    app.register_blueprint(main.bp)
    app.register_blueprint(settings.bp)
    app.register_blueprint(files.bp)
    app.register_blueprint(csv_tools.bp)
    app.register_blueprint(imports.bp)
