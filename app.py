from flask import Flask, render_template, jsonify
import db

app = Flask(__name__)

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/overview")
def overview():
    return jsonify(db.get_overview())

@app.route("/api/receiving")
def receiving():
    return jsonify(db.get_receiving())

@app.route("/api/blancco")
def blancco():
    return jsonify(db.get_blancco())

@app.route("/api/grading")
def grading():
    return jsonify(db.get_grading())

@app.route("/api/inventory")
def inventory():
    return jsonify(db.get_inventory())

@app.route("/api/sales")
def sales():
    return jsonify(db.get_sales())

@app.route("/api/rma")
def rma():
    return jsonify(db.get_rma())

@app.route("/api/compliance")
def compliance():
    return jsonify(db.get_compliance())

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5052, debug=False)
