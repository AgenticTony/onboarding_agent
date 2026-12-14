"""Authentication and principal resolution (WO-05).

``principals`` resolves a verified subject to membership rows;
``dependencies`` exposes that as FastAPI dependencies. Nothing in this
package reads a request header, a cookie or a token claim.
"""
